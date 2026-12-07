# -*- coding: utf-8 -*-
'''
Guardado de los estilos «Agrupación por áreas» (AG, ver area_aggregation.py).

Las coropletas solo las pinta el visor; aquí se guarda y publica lo que dibuja GeoServer:
- Los puntos (las reglas del editor, como un símbolo único), con la escala forzada a la parte
  más cercana: por debajo del menor min_scale de los niveles (incluido el de agrupación).
- Si hay un nivel de agrupación de puntos, reglas generadas (prefijo agcluster_, con filtro sobre
  `count` de PointStacker, como los «Puntos agrupados») en el rango de escalas del nivel: un punto
  suelto con el mismo símbolo y una regla por clase (círculo con el color de la clasificación).
  sld_builder las pone en un FeatureTypeStyle aparte con la transformación gs:PointStacker.
'''
import copy
import json
import logging

from django.db import transaction

from . import area_aggregation, symbolizer_factory, sld_builder, utils
from .models import Style, StyleLayer, Rule, Symbolizer

PREFIX = area_aggregation.CLUSTER_RULE_PREFIX
logger = logging.getLogger('gvsigol')


def _count_expr(operation, value):
    return {'type': 'expression', 'field': 'count', 'operation': operation, 'value': str(value)}


def _text_color(fill):
    '''Número oscuro sobre colores claros y blanco sobre oscuros.'''
    r, g, b = (int(fill[i:i + 2], 16) for i in (1, 3, 5))
    return '#222222' if (0.299 * r + 0.587 * g + 0.114 * b) / 255.0 > 0.6 else '#ffffff'


def _group_symbolizers(color, size):
    mark = {'type': 'MarkSymbolizer', 'order': 1, 'json': json.dumps({
        'opacity': 1, 'size': size, 'rotation': 0, 'well_known_name': 'circle',
        'fill': color, 'fill_opacity': 0.9, 'stroke': '#ffffff', 'stroke_width': 1.5,
        'stroke_opacity': 1, 'stroke_dash_array': 'none'})}
    text = {'type': 'TextSymbolizer', 'order': 0, 'json': json.dumps({
        'label': 'count', 'font_family': 'Arial', 'font_size': 12, 'font_weight': 'bold', 'font_style': 'normal',
        'fill': _text_color(color), 'fill_opacity': 1, 'halo_fill': '#ffffff', 'halo_fill_opacity': 0,
        'halo_radius': 1, 'anchor_point_x': 0.5, 'anchor_point_y': 0.8})}
    return [text, mark]


def _cluster_rules(json_data, config):
    '''
    Reglas del nivel de agrupación de puntos (o [] si no hay): un punto suelto con el símbolo de los
    puntos y una regla por clase (círculo con el color de la clasificación y el número), en el rango
    de escalas del nivel.
    '''
    level = area_aggregation.cluster_level(config)
    if level is None:
        return []
    low, high = level['min_scale'], level.get('max_scale') or -1
    point_syms = []
    for r in json_data.get('rules') or []:
        name = str((r.get('rule') or {}).get('name', ''))
        if name.endswith('_text') or name.startswith(PREFIX):
            continue
        for sym in r.get('symbolizers') or []:
            if sym.get('type') != 'TextSymbolizer':
                point_syms.append(copy.deepcopy(sym))
    rules = [{'rule': {'name': PREFIX + 'single', 'title': '1', 'abstract': '',
                       'filter': [_count_expr('is_greater_than_or_equal_to', 1), {'type': 'and'},
                                  _count_expr('is_less_than', 2)],
                       'minscale': low, 'maxscale': high, 'order': 900},
              'symbolizers': point_syms}]
    classes = area_aggregation.cluster_classes(config, level)
    for i, (start, stop, color) in enumerate(classes):
        flt = [_count_expr('is_greater_than_or_equal_to', start)]
        if stop is not None:
            flt += [{'type': 'and'}, _count_expr('is_less_than', stop)]
            title = str(start) if stop == start + 1 else '%s - %s' % (start, stop - 1)
        else:
            title = '>= %s' % start
        size = 22 + (14 * i // (len(classes) - 1) if len(classes) > 1 else 7)
        rules.append({'rule': {'name': PREFIX + 'c%d' % i, 'title': title, 'abstract': '', 'filter': flt,
                               'minscale': low, 'maxscale': high, 'order': 901 + i},
                      'symbolizers': _group_symbolizers(color, size)})
    return rules


def _points_rules(json_data, config):
    '''Reglas del editor (sin las de agrupación), solo más cerca que cualquier nivel.'''
    max_scale = -1 if config is None else area_aggregation.points_max_scale(config)
    rules = []
    for r in json_data.get('rules') or []:
        rule = dict(r.get('rule') or {})
        if str(rule.get('name', '')).startswith(PREFIX):
            continue
        rule['minscale'] = -1
        rule['maxscale'] = max_scale
        rules.append({**r, 'rule': rule})
    return rules


def all_rules(json_data, config):
    return _points_rules(json_data, config) + _cluster_rules(json_data, config)


def _save_rules(style, json_data, config):
    for r in all_rules(json_data, config):
        json_rule = r['rule']
        flt = json_rule.get('filter')
        rule = Rule(style=style, name=json_rule.get('name'), title=json_rule.get('title'), abstract='',
                    filter=json.dumps(flt) if flt else '',
                    minscale=json_rule.get('minscale'), maxscale=json_rule.get('maxscale'),
                    order=json_rule.get('order') or 0)
        rule.save()
        cluster_rule = rule.name.startswith(PREFIX)
        for sym in r.get('symbolizers') or []:
            symbolizer_factory.create_symbolizer_from_json(rule, sym, text_anchor=cluster_rule)


def _build_sld(style, layer):
    sld_body = sld_builder.build_sld(layer, style)
    text = sld_body.decode('utf-8', errors='replace') if isinstance(sld_body, bytes) else sld_body
    style.sld = text
    style.save(update_fields=['sld'])
    return sld_body


@transaction.atomic
def create_style(request, json_data, layer, gs, is_preview=False, config=None):
    name = json_data.get('name')
    if is_preview:
        name = name + '__tmp'
    claimed = utils.begin_style_creation(gs, name, layer)
    if claimed is False:
        return None
    if claimed is not None:
        return claimed
    is_default = utils.resolve_is_default(layer, json_data.get('is_default', False), is_preview)
    style = Style(name=name, title=json_data.get('title'), is_default=is_default,
                  minscale=-1, maxscale=-1, type='AG',
                  options=json.dumps(config) if config is not None else None)
    style.save()
    StyleLayer(style=style, layer=layer).save()
    _save_rules(style, json_data, config)
    sld_body = _build_sld(style, layer)
    return utils.publish_style(gs, layer, style, sld_body, is_preview=is_preview, raw=True)


@transaction.atomic
def update_style(request, json_data, layer, gs, style, is_preview=False, config=None):
    is_default = utils.set_default_style(layer, gs, style=style, is_preview=is_preview,
                                         is_default=json_data.get('is_default', False))
    style.title = json_data.get('title')
    style.minscale = -1
    style.maxscale = -1
    style.is_default = is_default
    style.type = 'AG'
    style.options = json.dumps(config) if config is not None else None
    style.save()
    for ru in Rule.objects.filter(style=style):
        Symbolizer.objects.filter(rule=ru).delete()
        ru.delete()
    _save_rules(style, json_data, config)
    sld_body = _build_sld(style, layer)
    if is_preview:
        if gs.createOverwrittenStyle(style.name, sld_body, True, raw=True):
            return style
        return None
    if gs.updateStyle(layer, style.name, sld_body, raw=True):
        gs.setLayerStyle(layer, style.name, style.is_default)
        return style
    if utils.reset_geoserver_style(gs, layer, style):
        gs.setLayerStyle(layer, style.name, style.is_default)
        return style
    return None


def _rules_json(style):
    '''Reglas guardadas de un estilo en el formato del editor (style_data.rules).'''
    rules = []
    for r in Rule.objects.filter(style=style).order_by('order', 'id'):
        if (r.name or '').startswith(PREFIX):
            continue
        syms = []
        for sym in Symbolizer.objects.filter(rule=r).order_by('order'):
            data = utils.symbolizer_to_json(sym)
            if not data.get('json'):
                continue
            syms.append({'type': data['type'], 'order': data['order'],
                         'json': json.dumps(json.loads(data['json'])[0]['fields'])})
        rules.append({'rule': {'name': r.name, 'title': r.title, 'abstract': '',
                               'filter': json.loads(r.filter) if r.filter else '',
                               'minscale': r.minscale, 'maxscale': r.maxscale, 'order': r.order},
                      'symbolizers': syms})
    return rules


def import_config(style, layer, gs, raw_config):
    '''
    Tras importar un SLD descargado de un estilo AG (services.sld_import, con las reglas de los
    puntos ya guardadas): lo convierte en un estilo AG con su configuración. Si la configuración
    no vale en esta instalación (p. ej. no existen las capas de zonas), deja un estilo normal de los
    puntos visible a todas las escalas. Devuelve True si queda como AG.
    '''
    try:
        config = area_aggregation.normalize(raw_config)
        area_aggregation.resolve(None, layer, config)
        area_aggregation.cluster_breaks(layer, config)
    except area_aggregation.AggregationError as e:
        logger.warning('Importar SLD: la agrupación por áreas no se puede recrear en la capa %s: %s', layer.name, e)
        Rule.objects.filter(style=style).update(minscale=-1, maxscale=-1)
        sld_body = sld_builder.build_sld(layer, style, single_symbol=True)
        if gs.updateStyle(layer, style.name, sld_body):
            gs.setLayerStyle(layer, style.name, style.is_default)
        return False
    json_data = {'title': style.title, 'is_default': style.is_default, 'rules': _rules_json(style)}
    return bool(update_style(None, json_data, layer, gs, style, config=config))


def get_conf(request, layer_id):
    from . import services_unique_symbol
    return services_unique_symbol.get_conf(request, layer_id)
