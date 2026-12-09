# -*- coding: utf-8 -*-
'''
«Copiar estilo de otra capa»: crea en una capa un estilo nuevo idéntico a uno de otra capa.

Lo usan la administración (views.style_copy_*) y el editor de simbología del visor (editor_api).

- Origen: cualquier capa (no externa) que el usuario pueda leer; el estilo debe ser suyo.
- Destino: la capa en la que el usuario puede editar estilos (editor_service.can_edit_style).
- La copia es completa (services.clone_layer_style: reglas, filtros, escalas, simbolizadores con
  sus opciones avanzadas y etiquetas) y se publica en GeoServer con un nombre nuevo y único.
- Antes de copiar, check_copy avisa de los campos que usa el estilo y no tiene la capa de destino
  y de si el tipo de geometría es distinto; la copia se permite igualmente (decisión de producto:
  avisar y dejar copiar).
- No se copian los estilos que dependen de otras capas por id (agrupación por áreas, coropletas
  multiescala) ni los tipos que la capa de destino no admite.
'''
import json
import logging
import re

from django.db import transaction
from django.utils.translation import gettext as _
from lxml import etree

from gvsigol_services import utils as service_utils
from gvsigol_services.models import Layer

from . import area_aggregation, editor_service, services, sld_builder, utils
from .editor_service import EditorError
from .models import Rule, Style, StyleLayer, Symbolizer

logger = logging.getLogger('gvsigol')

# Dependen de otras capas por id (zone_layer_id, layer_id de cada nivel): no se pueden copiar
NOT_COPYABLE_TYPES = ('AG', 'MS')
# Se publican con raw=True (extensiones de GeoServer que no pasan la validación del esquema)
RAW_TYPES = ('CP',)
# Claves de los JSON (filtros y opciones) cuyo valor es un nombre de campo
FIELD_KEYS = ('field', 'property_name', 'rotation_field')
MAX_SOURCE_LAYERS = 50
MAX_SCANNED_LAYERS = 1000


# --- Capas y estilos de origen ---------------------------------------------------------------------

def _readable(request, layer):
    if layer is None or layer.external:
        return False
    try:
        return bool(service_utils.can_read_layer(request, layer))
    except Exception:
        logger.exception('Error comprobando la lectura de la capa %s', getattr(layer, 'name', ''))
        return False


def _copyable_styles(layer):
    links = (StyleLayer.objects.filter(layer=layer).select_related('style')
             .exclude(style__name__endswith=editor_service.TMP_SUFFIX).order_by('style__order', 'style_id'))
    return [link.style for link in links]


def style_brief(style):
    return {
        'id': style.id,
        'name': style.name,
        'title': style.title or style.name,
        'type': style.type,
        'is_default': style.is_default,
        'copyable': style.type not in NOT_COPYABLE_TYPES,
    }


def layer_brief(layer):
    group = getattr(layer, 'layer_group', None)
    return {
        'id': layer.id,
        'name': layer.name,
        'title': layer.title or layer.name,
        'workspace': layer.datastore.workspace.name if layer.datastore_id else '',
        'group': (group.title or group.name) if group is not None else '',
    }


def source_layers(request, target_layer, query='', limit=MAX_SOURCE_LAYERS):
    '''
    Capas de las que se puede copiar un estilo a target_layer: legibles por el usuario, no externas,
    con al menos un estilo y distintas de la de destino. Filtra por título o nombre con «query».
    Devuelve [{'layer': {...}, 'styles': [{...}]}] ordenado por título.
    '''
    qs = (Layer.objects.filter(external=False, stylelayer__isnull=False)
          .exclude(id=target_layer.id)
          .select_related('datastore__workspace', 'layer_group')
          .distinct().order_by('title', 'id'))
    query = (query or '').strip()
    if query:
        from django.db.models import Q
        qs = qs.filter(Q(title__icontains=query) | Q(name__icontains=query))
    out = []
    for layer in qs[:MAX_SCANNED_LAYERS]:
        if not _readable(request, layer):
            continue
        styles = [style_brief(s) for s in _copyable_styles(layer)]
        if not styles:
            continue
        out.append({'layer': layer_brief(layer), 'styles': styles})
        if len(out) >= limit:
            break
    return out


def get_source(request, layer_id, style_id):
    '''(capa, estilo) de origen: la capa legible y el estilo suyo (no temporal). 404 si no.'''
    try:
        layer_id, style_id = int(layer_id), int(style_id)
    except (TypeError, ValueError):
        raise EditorError(_('Not found'), 404)
    layer = Layer.objects.filter(id=layer_id).select_related('datastore__workspace__server').first()
    if not _readable(request, layer):
        # Sin distinguir «no existe» de «no puedes leerla»
        raise EditorError(_('Not found'), 404)
    link = StyleLayer.objects.filter(layer=layer, style_id=style_id).select_related('style').first()
    if link is None or link.style.name.endswith(editor_service.TMP_SUFFIX):
        raise EditorError(_('Not found'), 404)
    return layer, link.style


# --- Campos que usa un estilo ----------------------------------------------------------------------

def _json(text):
    if not text:
        return None
    if isinstance(text, (dict, list)):
        return text
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _walk_fields(data, found):
    '''Nombres de campo de un filtro u opciones en JSON (claves de FIELD_KEYS y partes de etiqueta).'''
    if isinstance(data, dict):
        for key, value in data.items():
            if key in FIELD_KEYS and isinstance(value, str) and value.strip():
                found.add(value.strip())
            elif key == 'parts' and isinstance(value, list):
                for part in value:
                    if isinstance(part, dict) and part.get('type') == 'field' and isinstance(part.get('name'), str):
                        if part['name'].strip():
                            found.add(part['name'].strip())
            if isinstance(value, (dict, list)):
                _walk_fields(value, found)
    elif isinstance(data, list):
        for item in data:
            _walk_fields(item, found)


def _sld_fields(sld_text):
    '''ogc:PropertyName de un SLD guardado (estilos CS y MC).'''
    found = set()
    if not sld_text:
        return found
    try:
        text = re.sub(r'^\s*<\?xml[^>]*\?>', '', sld_text)
        root = etree.fromstring(text.encode('utf-8'), parser=etree.XMLParser(resolve_entities=False,
                                                                               no_network=True))
    except Exception:
        logger.warning('SLD no legible al buscar sus campos')
        return found
    for node in root.xpath('//*[local-name()="PropertyName"]'):
        name = (node.text or '').strip()
        if name:
            found.add(name)
    return found


def style_fields(style):
    '''Nombres de campo que usa un estilo: filtros, etiquetas, rotaciones, prioridades, SLD.'''
    if style.type in services.SLD_STORED_TYPES:
        return sorted(_sld_fields(style.sld))
    found = set()
    for rule in Rule.objects.filter(style=style):
        _walk_fields(_json(rule.filter), found)
        for sym in Symbolizer.objects.filter(rule=rule):
            child = services.concrete_symbolizer(sym)
            if child is None:
                continue
            if type(child).__name__ == 'TextSymbolizer' and (child.label or '').strip():
                found.add(child.label.strip())
            _walk_fields(_json(getattr(child, 'options', None)), found)
    return sorted(found)


# --- Capa de destino: campos y geometría -----------------------------------------------------------

def geometry_kind(geom_type):
    ''''point' | 'line' | 'polygon' | None a partir del tipo de PostGIS (MULTIPOLYGON…).'''
    text = (geom_type or '').upper()
    if 'POINT' in text:
        return 'point'
    if 'LINE' in text:
        return 'line'
    if 'POLYGON' in text or 'SURFACE' in text:
        return 'polygon'
    return None


def layer_columns(layer):
    '''{'fields': set de columnas (también la geométrica), 'geometry': kind} o None si no se puede leer.'''
    if layer.type not in editor_service.VECTOR_LAYER_TYPES:
        return None
    try:
        con, table, schema = layer.get_db_connection()
        try:
            info = area_aggregation.table_info(con, schema, table)
        finally:
            con.close()
    except Exception:
        logger.exception('Error leyendo las columnas de la capa %s', layer.name)
        return None
    fields = set(info['fields'])
    geom = info.get('geom')
    if geom:
        fields.add(geom['column'])
    return {'fields': fields, 'geometry': geometry_kind(geom['type']) if geom else None}


# --- Comprobación y copia --------------------------------------------------------------------------

def check_copy(source_layer, style, target_layer):
    '''
    Lo que conviene saber antes de copiar. No lanza excepciones por avisos:
    {'copyable', 'reason', 'missing_fields', 'fields', 'source_geometry', 'target_geometry',
     'geometry_mismatch', 'fields_checked'}
    '''
    out = {
        'style': style_brief(style),
        'copyable': True,
        'reason': '',
        'fields': [],
        'missing_fields': [],
        'fields_checked': False,
        'source_geometry': None,
        'target_geometry': None,
        'geometry_mismatch': False,
    }
    if style.type in NOT_COPYABLE_TYPES:
        out['copyable'] = False
        out['reason'] = _('This style type depends on other layers and cannot be copied')
        return out
    if style.type not in editor_service.allowed_types(target_layer):
        out['copyable'] = False
        out['reason'] = _('Style type not allowed for this layer')
        return out
    out['fields'] = style_fields(style)
    target = layer_columns(target_layer)
    if target is not None:
        out['fields_checked'] = True
        out['missing_fields'] = [f for f in out['fields'] if f not in target['fields']]
        out['target_geometry'] = target['geometry']
    source = layer_columns(source_layer)
    if source is not None:
        out['source_geometry'] = source['geometry']
    out['geometry_mismatch'] = bool(out['source_geometry'] and out['target_geometry']
                                    and out['source_geometry'] != out['target_geometry'])
    return out


def _new_name(target_layer, gs):
    '''<ws>_<capa>_<n> libre en gvSIG y en GeoServer.'''
    ws = target_layer.datastore.workspace.name
    index = utils.get_next_index(target_layer)
    for _attempt in range(1000):
        suffix = '_%d' % index
        name = ('%s_%s' % (ws, target_layer.name))[:100 - len(suffix)] + suffix
        if not Style.objects.filter(name=name).exists() and gs.getStyle(name) is None:
            return name
        index += 1
    raise EditorError(_('Error creating style'), 400)


def copy_style(source_layer, style, target_layer, gs, is_default=False, title=None):
    '''
    Crea en target_layer una copia de «style» (de source_layer) y la publica en GeoServer.
    Devuelve el Style nuevo. EditorError si no se puede copiar o GeoServer la rechaza.
    Los permisos los comprueba quien llama (get_source y editor_service.get_editable_layer).
    '''
    check = check_copy(source_layer, style, target_layer)
    if not check['copyable']:
        raise EditorError(check['reason'], 400)
    title = (title or '').strip()[:100] or style.title or style.name
    name = _new_name(target_layer, gs)
    with transaction.atomic():
        new = services.clone_layer_style(Style.objects.get(id=style.id), target_layer,
                                         new_style_name=name, source_layer=source_layer)
        new.title = title
        new.is_default = utils.resolve_is_default(target_layer, is_default)
        new.order = StyleLayer.objects.filter(layer=target_layer).count()
        new.save(update_fields=['title', 'is_default', 'order'])
        StyleLayer(style=new, layer=target_layer).save()
        if new.type in services.SLD_STORED_TYPES:
            sld_body = utils.encode_xml(new.sld)
        else:
            sld_body = sld_builder.build_sld(target_layer, new)
        published = utils.publish_style(gs, target_layer, new, sld_body, raw=new.type in RAW_TYPES)
        if published is None:
            # La excepción deshace la transacción (estilo, reglas y enlace con la capa)
            raise EditorError(getattr(gs, 'last_style_error', None) or _('Error creating style'), 400)
    editor_service._after_save(target_layer, gs, published, name)
    return Style.objects.get(id=published.id)
