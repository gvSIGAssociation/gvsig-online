# -*- coding: utf-8 -*-
"""Configuración ligada a capas y proyecto que no forma parte de la capa en sí.

Exportación (serialize_*) e importación (apply_*) de:
  - capa: topología, recorte de descargas, campos calculados (Trigger) y
    disparadores de conexión (LayerConnectionTrigger);
  - proyecto: filtros favoritos compartidos y atribuciones;
  - vistas compartidas: ids de capa del origen → destino.

Criterios al importar:
  - Solo se aplica a capas creadas por la importación (nunca a las reutilizadas).
  - Nada ejecutable viaja en el paquete: los campos calculados se enlazan con
    el procedimiento del destino por su firma y los disparadores de conexión
    con uno que ya exista en la conexión de la capa con el mismo nombre (y que
    el usuario pueda usar). Si no existe, se avisa.
  - Lo que se crea queda en el registro de la importación (ledger) o cuelga
    de la capa/proyecto y se borra con ellos.
"""
import json
import logging
import re

from django.utils.html import strip_tags
from django.utils.translation import gettext as _

from gvsigol_core.project_package.ledger import record

LOG = logging.getLogger('gvsigol')

_TOPOLOGY_FIELDS = (
    'no_overlap', 'no_gaps', 'must_be_covered_by', 'covered_by_layer',
    'must_not_overlap_with', 'overlap_layers', 'must_be_contiguous', 'contiguous_tolerance',
)

_ATTRIBUTION_FIELDS = (
    'name', 'description', 'other_title', 'other_text', 'logo_internal_path', 'logo_public_url',
    'is_active', 'copyright_notice', 'help_text', 'contact_organization', 'contact_person',
    'contact_address', 'contact_phone', 'contact_email', 'legal_notice', 'modal_section_order',
)


# ── Exportación ──────────────────────────────────────────────────────────────

def serialize_layer_extras(layer):
    """Extras de una capa (dict; vacío si no tiene ninguno)."""
    from gvsigol_services.models import DownloadClipLayer, LayerConnectionTrigger, LayerTopologyConfiguration, Trigger

    out = {}
    topo = LayerTopologyConfiguration.objects.filter(layer=layer).first()
    if topo is not None:
        out['topology'] = {f: getattr(topo, f) for f in _TOPOLOGY_FIELDS}
    clip = DownloadClipLayer.objects.filter(layer=layer).first()
    if clip is not None:
        out['download_clip'] = {
            'label': clip.label, 'order': clip.order, 'active': clip.active,
            'filter_fields': clip.filter_fields or [],
        }
    calc = [
        {'field': t.field, 'procedure': t.procedure.signature}
        for t in Trigger.objects.filter(layer=layer).select_related('procedure')
    ]
    if calc:
        out['calculated_fields'] = calc
    conn = [
        {'trigger': lt.trigger.name, 'field_name': lt.field_name, 'is_enabled': lt.is_enabled}
        for lt in LayerConnectionTrigger.objects.filter(layer=layer).select_related('trigger')
    ]
    if conn:
        out['connection_triggers'] = conn
    return out


def serialize_project_extras(project, eid_by_layer_pk):
    """Filtros favoritos compartidos y atribuciones del proyecto."""
    from gvsigol_services.models import AttributionConfig, AttributionProjectMembership, FavoriteFilter

    out = {}
    filters = []
    for ff in FavoriteFilter.objects.filter(project=project, share_filter=True).order_by('id'):
        eid = eid_by_layer_pk.get(ff.layer_id)
        if not eid:
            continue
        filters.append({
            'name': ff.name, 'description': ff.description, 'layer_export_id': eid,
            'filter_data': ff.filter_data, 'created_by': ff.created_by,
        })
    if filters:
        out['favorite_filters'] = filters

    attributions = {}
    specific = AttributionConfig.objects.filter(
        kind=AttributionConfig.KIND_PROJECT_SPECIFIC, project=project,
    ).first()
    if specific is not None:
        data = {f: getattr(specific, f) for f in _ATTRIBUTION_FIELDS}
        data['attachments'] = [
            {'internal_path': a.internal_path, 'public_url': a.public_url,
             'description': a.description, 'order': a.order}
            for a in specific.attachments.all()
        ]
        data['links'] = [
            {'url': lk.url, 'description': lk.description, 'order': lk.order}
            for lk in specific.links.all()
        ]
        attributions['project_specific'] = data
    generic = sorted(set(
        AttributionProjectMembership.objects.filter(project=project).values_list('config__name', flat=True)
    ))
    if generic:
        attributions['generic_memberships'] = generic
    if attributions:
        out['attributions'] = attributions
    return out


# ── Importación: capa ────────────────────────────────────────────────────────

def _remap_relation(value, resolver):
    """'esquema.tabla' del origen → la tabla cargada en el destino (o igual)."""
    if not isinstance(value, str) or '.' not in value or resolver is None:
        return value
    schema, table = value.split('.', 1)
    target = resolver(schema, table)
    return '%s.%s' % target if target else value


# Las comprobaciones de topología (gvsigol_services.views) ponen estas
# referencias tal cual en el SQL: solo se aceptan identificadores simples.
_PLAIN_RELATION = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$')


def _clean_topology(data, resolver):
    from gvsigol_services.models import LayerTopologyConfiguration

    fields = {}
    for f in _TOPOLOGY_FIELDS:
        if f not in data:
            continue
        val = data[f]
        if f == 'covered_by_layer':
            val = _remap_relation(val, resolver) if val else None
            if val is not None and not (isinstance(val, str) and _PLAIN_RELATION.match(val)):
                val = None
        elif f == 'overlap_layers':
            if not isinstance(val, list):
                continue
            val = [_remap_relation(v, resolver) for v in val if isinstance(v, str)]
            val = [v for v in val if _PLAIN_RELATION.match(v)]
        elif f == 'contiguous_tolerance':
            if not isinstance(val, (int, float)) or isinstance(val, bool):
                continue
            val = float(val)
        elif not isinstance(val, bool):
            continue
        fields[f] = val
    # Una regla sin capa de referencia válida queda desactivada.
    if fields.get('must_be_covered_by') and not fields.get('covered_by_layer'):
        fields['must_be_covered_by'] = False
    if fields.get('must_not_overlap_with') and not fields.get('overlap_layers'):
        fields['must_not_overlap_with'] = False
    # Validación del propio modelo (longitudes): campos que no la pasan se descartan.
    obj = LayerTopologyConfiguration(**fields)
    for f in list(fields):
        try:
            obj._meta.get_field(f).clean(getattr(obj, f), obj)
        except Exception:
            fields.pop(f)
    return fields


def apply_layer_extras(layer_entry, lyr, user, report, relation_resolver=None):
    """Aplica los extras del paquete a *lyr* (capa recién creada por la importación)."""
    extras = layer_entry.get('extras')
    if not isinstance(extras, dict) or not extras:
        return
    label = lyr.name
    for key, fn in (
        ('topology', _apply_topology),
        ('download_clip', _apply_download_clip),
        ('calculated_fields', _apply_calculated_fields),
        ('connection_triggers', _apply_connection_triggers),
    ):
        data = extras.get(key)
        if not data:
            continue
        try:
            if key == 'topology':
                fn(lyr, data, report, relation_resolver)
            elif key == 'connection_triggers':
                fn(lyr, data, report, user)
            else:
                fn(lyr, data, report)
        except Exception as exc:
            LOG.warning('Package import: could not apply %s to layer %s: %s', key, label, exc, exc_info=True)
            report.append({
                'layer_extra_failed': {'layer': label, 'kind': key, 'error': str(exc)[:300]},
                'warning': _('Layer "%(layer)s": %(kind)s could not be restored.') % {
                    'layer': label, 'kind': key},
            })


def _apply_topology(lyr, data, report, resolver):
    from gvsigol_services.models import LayerTopologyConfiguration

    if not isinstance(data, dict):
        return
    fields = _clean_topology(data, resolver)
    if not fields:
        return
    LayerTopologyConfiguration.objects.update_or_create(layer=lyr, defaults=fields)
    report.append({'layer_topology_restored': {'layer': lyr.name}})


def _apply_download_clip(lyr, data, report):
    from gvsigol_services.models import DownloadClipLayer

    if not isinstance(data, dict):
        return
    order = data.get('order')
    filter_fields = data.get('filter_fields')
    DownloadClipLayer.objects.get_or_create(layer=lyr, defaults={
        'label': (data.get('label') or '')[:150] or None,
        'order': order if isinstance(order, int) and not isinstance(order, bool) else 100,
        'active': bool(data.get('active', True)),
        'filter_fields': [f for f in filter_fields if isinstance(f, str)] if isinstance(filter_fields, list) else [],
    })
    report.append({'download_clip_restored': {'layer': lyr.name}})


def _layer_columns(lyr):
    """Columnas de la tabla de la capa en el destino (set) o None si no se puede leer."""
    try:
        from gvsigol_services.utils import get_db_connect_from_layer

        i, table, schema = get_db_connect_from_layer(lyr)
        try:
            return set(i.get_fields(table, schema=schema))
        finally:
            i.close()
    except Exception:
        return None


def _apply_calculated_fields(lyr, data, report):
    from gvsigol_services.models import Trigger, TriggerProcedure

    if not isinstance(data, list):
        return
    columns = _layer_columns(lyr)
    for item in data:
        if not isinstance(item, dict):
            continue
        field = item.get('field')
        signature = item.get('procedure')
        if not isinstance(field, str) or not isinstance(signature, str):
            continue
        proc = TriggerProcedure.objects.filter(signature=signature).first()
        problem = None
        if proc is None:
            problem = 'procedure_not_found'
        elif columns is None or field not in columns:
            problem = 'field_not_found'
        elif Trigger.objects.filter(layer=lyr, field=field, procedure=proc).exists():
            continue
        if problem:
            report.append({
                'calculated_field_skipped': {'layer': lyr.name, 'field': field,
                                             'procedure': signature[:150], 'reason': problem},
                'warning': _('Layer "%(layer)s": the calculated field "%(field)s" was not restored.') % {
                    'layer': lyr.name, 'field': field},
            })
            continue
        trigger = Trigger.objects.create(layer=lyr, field=field, procedure=proc)
        try:
            trigger.install()
        except Exception as exc:
            trigger.delete()
            report.append({
                'calculated_field_skipped': {'layer': lyr.name, 'field': field,
                                             'procedure': signature[:150], 'reason': str(exc)[:200]},
                'warning': _('Layer "%(layer)s": the calculated field "%(field)s" was not restored.') % {
                    'layer': lyr.name, 'field': field},
            })
            continue
        record('calculated_field', id=trigger.id)
        report.append({'calculated_field_restored': {'layer': lyr.name, 'field': field}})


def _apply_connection_triggers(lyr, data, report, user):
    from gvsigol_services.models import ConnectionTrigger, LayerConnectionTrigger

    if not isinstance(data, list):
        return
    connection = getattr(lyr.datastore, 'connection', None) if lyr.datastore_id else None
    columns = None
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get('trigger'), str):
            continue
        name = item['trigger']
        field_name = item.get('field_name') if isinstance(item.get('field_name'), str) else None
        trigger = (
            ConnectionTrigger.objects.filter(connection=connection, name=name).first()
            if connection is not None else None
        )
        problem = None
        if trigger is None:
            problem = 'trigger_not_found'
        elif user is None or not trigger.can_use(user):
            problem = 'permission_denied'
        elif trigger.is_calculated_field and not field_name:
            problem = 'field_required'
        elif LayerConnectionTrigger.objects.filter(layer=lyr, trigger=trigger).exists():
            continue
        elif trigger.is_calculated_field and LayerConnectionTrigger.objects.filter(
            layer=lyr, field_name=field_name, trigger__is_calculated_field=True,
        ).exists():
            problem = 'field_in_use'
        if problem is None and field_name:
            # field_name se sustituye como texto en el SQL del disparador
            # ({target_field}): solo se acepta una columna real de la tabla.
            if columns is None:
                columns = _layer_columns(lyr)
            if columns is None or field_name not in columns:
                problem = 'field_not_found'
        if problem:
            report.append({
                'connection_trigger_skipped': {'layer': lyr.name, 'trigger': name[:150], 'reason': problem},
                'warning': _(
                    'Layer "%(layer)s": the trigger "%(trigger)s" was not assigned '
                    '(it must exist in the layer connection and be usable by you).'
                ) % {'layer': lyr.name, 'trigger': name},
            })
            continue
        link = LayerConnectionTrigger.objects.create(
            layer=lyr, trigger=trigger, field_name=field_name,
            created_by=getattr(user, 'username', '') or '', is_enabled=True,
        )
        ok, msg = link.install()
        if not ok:
            link.delete()
            report.append({
                'connection_trigger_skipped': {'layer': lyr.name, 'trigger': name[:150], 'reason': str(msg)[:200]},
                'warning': _(
                    'Layer "%(layer)s": the trigger "%(trigger)s" could not be installed.'
                ) % {'layer': lyr.name, 'trigger': name},
            })
            continue
        record('connection_trigger', id=link.id)
        if item.get('is_enabled') is False:
            try:
                link.disable()
            except Exception:
                LOG.warning('Could not disable trigger %s on %s', name, lyr.name, exc_info=True)
        report.append({'connection_trigger_restored': {'layer': lyr.name, 'trigger': name}})


# ── Importación: proyecto ────────────────────────────────────────────────────

def apply_project_extras(extras, project, id_map, username, report):
    """Filtros favoritos compartidos y atribuciones del proyecto recién creado."""
    if not isinstance(extras, dict):
        return
    try:
        _apply_favorite_filters(extras.get('favorite_filters') or [], project, id_map, username, report)
    except Exception as exc:
        LOG.warning('Package import: favorite filters failed: %s', exc, exc_info=True)
        report.append({'favorite_filters_failed': str(exc)[:300]})
    try:
        _apply_attributions(extras.get('attributions') or {}, project, username, report)
    except Exception as exc:
        LOG.warning('Package import: attributions failed: %s', exc, exc_info=True)
        report.append({'attributions_failed': str(exc)[:300]})


def _apply_favorite_filters(items, project, id_map, username, report):
    from gvsigol_services.models import FavoriteFilter

    n = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        layer_id = id_map.get(item.get('layer_export_id'))
        name = item.get('name')
        if not layer_id or not isinstance(name, str) or not name.strip():
            continue
        data = item.get('filter_data')
        if not isinstance(data, dict):
            continue
        created_by = item.get('created_by') if isinstance(item.get('created_by'), str) else ''
        FavoriteFilter.objects.get_or_create(
            name=name[:150], project=project, layer_id=layer_id,
            created_by=(created_by or username or '')[:100],
            defaults={
                'description': (item.get('description') or '')[:500] or None,
                'share_filter': True,
                'filter_data': data,
            },
        )
        n += 1
    if n:
        report.append({'favorite_filters_restored': n})


def _str_or_none(value, max_len=None):
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    return value[:max_len] if max_len else value


def _apply_attributions(data, project, username, report):
    from gvsigol_services.models import (
        AttributionAttachment,
        AttributionConfig,
        AttributionLink,
        AttributionProjectMembership,
    )

    if not isinstance(data, dict):
        return
    spec = data.get('project_specific')
    if isinstance(spec, dict) and not AttributionConfig.objects.filter(
        kind=AttributionConfig.KIND_PROJECT_SPECIFIC, project=project,
    ).exists():
        fields = {}
        for f in _ATTRIBUTION_FIELDS:
            if f not in spec:
                continue
            val = spec[f]
            if f == 'is_active':
                fields[f] = bool(val)
            elif f == 'modal_section_order':
                fields[f] = [v for v in val if isinstance(v, str)] if isinstance(val, list) else []
            else:
                max_len = getattr(AttributionConfig._meta.get_field(f), 'max_length', None)
                fields[f] = _str_or_none(val, max_len)
        fields['name'] = fields.get('name') or project.name
        cfg = AttributionConfig.objects.create(
            kind=AttributionConfig.KIND_PROJECT_SPECIFIC, project=project,
            created_by=(username or '')[:100], **fields
        )
        for att in spec.get('attachments') or []:
            if isinstance(att, dict) and isinstance(att.get('internal_path'), str) and att['internal_path']:
                order = att.get('order')
                AttributionAttachment.objects.create(
                    config=cfg, internal_path=att['internal_path'][:1024],
                    public_url=_str_or_none(att.get('public_url'), 1024),
                    description=_str_or_none(att.get('description'), 500),
                    order=order if isinstance(order, int) and not isinstance(order, bool) else 0,
                )
        for lk in spec.get('links') or []:
            if not isinstance(lk, dict) or not isinstance(lk.get('url'), str):
                continue
            url = strip_tags(lk['url']).strip()
            if not url:
                continue
            desc = lk.get('description')
            desc = strip_tags(desc).strip() if isinstance(desc, str) else None
            order = lk.get('order')
            AttributionLink.objects.create(
                config=cfg, url=url[:1024], description=(desc or None) and desc[:500],
                order=order if isinstance(order, int) and not isinstance(order, bool) else 0,
            )
        report.append({'attributions_restored': {'kind': 'project_specific'}})
        if fields.get('logo_internal_path') or spec.get('attachments'):
            report.append({
                'attributions_files_note': True,
                'warning': _(
                    'The attributions logo and attachments point to files of the file manager; '
                    'copy them to this server if they do not exist.'
                ),
            })
    missing = []
    for name in data.get('generic_memberships') or []:
        if not isinstance(name, str):
            continue
        cfg = AttributionConfig.objects.filter(kind=AttributionConfig.KIND_GENERIC, name=name).order_by('id').first()
        if cfg is None:
            missing.append(name)
            continue
        AttributionProjectMembership.objects.get_or_create(config=cfg, project=project)
    if missing:
        report.append({
            'attributions_generic_missing': missing[:20],
            'warning': _('Generic attributions not found on this server: %(names)s.') % {
                'names': ', '.join(missing[:20])},
        })


# ── Vistas compartidas ───────────────────────────────────────────────────────

_VIEWER_LAYER_ID = re.compile(r'^layer-(\d+)$')


def remap_shared_view_state(state, layer_ids):
    """Cambia los ids de capa del visor (layer-<id>) del origen por los del destino.

    layer_ids: {id_origen: id_destino}. Las referencias a capas que no se han
    importado se quitan: su id podría ser el de otra capa del destino.
    Devuelve el texto del estado (igual si no es JSON o no hay nada que cambiar).
    """
    if not state:
        return state
    try:
        data = json.loads(state)
    except (TypeError, ValueError):
        return state
    if not isinstance(data, dict):
        return state

    def _map(value):
        """Nuevo id, None si es de una capa no importada, o el valor si no es layer-<n>."""
        if not isinstance(value, str):
            return value
        m = _VIEWER_LAYER_ID.match(value)
        if not m:
            return value
        new = layer_ids.get(int(m.group(1)))
        return 'layer-%d' % new if new else None

    layers = data.get('layers')
    if isinstance(layers, dict):
        new_layers = {}
        for key, val in layers.items():
            nk = _map(key)
            if nk is None:
                continue
            if isinstance(val, dict) and 'id' in val:
                val = dict(val)
                nid = _map(val['id'])
                if nid is not None:
                    val['id'] = nid
            new_layers[nk] = val
        data['layers'] = new_layers
    checked = data.get('checkedLayers')
    if isinstance(checked, list):
        data['checkedLayers'] = [v for v in (_map(c) for c in checked) if v is not None]
    if 'baseLayerId' in data:
        base = _map(data['baseLayerId'])
        data['baseLayerId'] = base
        if base is None:
            data.pop('baseLayerOpacity', None)
    return json.dumps(data, ensure_ascii=False)
