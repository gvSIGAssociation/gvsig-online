# -*- coding: utf-8 -*-
'''
Guardado de los estilos «Coropletas multiescala» (MS, ver multiscale.py).

Aquí se genera y publica lo que dibuja GeoServer: el nivel de la propia capa, con una regla por
clase (cortes fijos calculados al guardar), otra para los polígonos sin valor y, si se piden, las
etiquetas; todas en el rango de escalas de ese nivel. Los demás niveles los pinta el visor.
'''
import json
import logging

from django.db import transaction
from django.utils.translation import gettext as _

from . import multiscale, symbolizer_factory, sld_builder, utils
from .models import Style, StyleLayer, Rule, Symbolizer

logger = logging.getLogger('gvsigol')


def _expr(field, operation, value=None):
    out = {'type': 'expression', 'field': field, 'operation': operation}
    if value is not None:
        out['value'] = str(value)
    return out


def _polygon(config, color):
    return {'type': 'PolygonSymbolizer', 'order': 0, 'json': json.dumps({
        'fill': color, 'fill_opacity': config['fill_opacity'], 'stroke': config['stroke_color'],
        'stroke_width': config['stroke_width'], 'stroke_opacity': 1, 'stroke_dash_array': 'none'})}


def _label(field):
    return {'type': 'TextSymbolizer', 'order': 1, 'json': json.dumps({
        'label': field, 'font_family': 'Arial', 'font_size': 11, 'font_weight': 'normal',
        'font_style': 'normal', 'fill': '#222222', 'fill_opacity': 1, 'halo_fill': '#ffffff',
        'halo_fill_opacity': 0.8, 'halo_radius': 1.5})}


def _format(value):
    return ('%d' % value) if float(value) == int(value) else ('%s' % round(value, 4))


def all_rules(config):
    '''Reglas del nivel de la propia capa (formato del editor: [{rule, symbolizers}]).'''
    level = multiscale.self_level(config)
    if level is None:
        return []
    field = level['value_field']
    low = level['min_scale'] if level['min_scale'] is not None else -1
    high = level['max_scale'] if level['max_scale'] is not None else -1
    rules = []
    for i, (start, stop, color) in enumerate(multiscale.classes(config, level.get('breaks') or [])):
        flt = [_expr(field, 'is_greater_than_or_equal_to', start)]
        if stop is not None:
            flt += [{'type': 'and'}, _expr(field, 'is_less_than', stop)]
        if i == 0:
            # La primera clase también se lleva los valores por debajo del mínimo (datos nuevos)
            flt = [_expr(field, 'is_less_than', stop)] if stop is not None else [_expr(field, 'is_not_null')]
        title = '%s – %s' % (_format(start), _format(stop)) if stop is not None else '≥ %s' % _format(start)
        rules.append({'rule': {'name': multiscale.CLASS_RULE_PREFIX + str(i), 'title': title, 'abstract': '',
                               'filter': flt, 'minscale': low, 'maxscale': high, 'order': i},
                      'symbolizers': [_polygon(config, color)]})
    rules.append({'rule': {'name': multiscale.NO_DATA_RULE, 'title': _('No data'), 'abstract': '',
                           'filter': [_expr(field, 'is_null')], 'minscale': low, 'maxscale': high,
                           'order': len(rules)},
                  'symbolizers': [_polygon(config, config['classification']['no_data_color'])]})
    if config.get('show_labels') and level.get('label_field'):
        rules.append({'rule': {'name': 'ms_labels_text', 'title': level['label_field'], 'abstract': '',
                               'filter': '', 'minscale': low, 'maxscale': high, 'order': len(rules)},
                      'symbolizers': [_label(level['label_field'])]})
    return rules


def _save_rules(style, config):
    for r in all_rules(config):
        json_rule = r['rule']
        flt = json_rule.get('filter')
        rule = Rule(style=style, name=json_rule['name'], title=json_rule['title'], abstract='',
                    filter=json.dumps(flt) if flt else '', minscale=json_rule['minscale'],
                    maxscale=json_rule['maxscale'], order=json_rule['order'])
        rule.save()
        for sym in r['symbolizers']:
            symbolizer_factory.create_symbolizer_from_json(rule, sym)


def _build_sld(style, layer):
    sld_body = sld_builder.build_sld(layer, style)
    style.sld = sld_body.decode('utf-8', errors='replace') if isinstance(sld_body, bytes) else sld_body
    style.save(update_fields=['sld'])
    return sld_body


@transaction.atomic
def create_style(json_data, layer, gs, config, is_preview=False):
    name = json_data.get('name')
    if is_preview:
        name = name + '__tmp'
    claimed = utils.begin_style_creation(gs, name, layer)
    if claimed is False:
        return None
    if claimed is not None:
        return claimed
    is_default = utils.resolve_is_default(layer, json_data.get('is_default', False), is_preview)
    style = Style(name=name, title=json_data.get('title'), is_default=is_default, minscale=-1, maxscale=-1,
                  type='MS', options=json.dumps(config))
    style.save()
    StyleLayer(style=style, layer=layer).save()
    _save_rules(style, config)
    sld_body = _build_sld(style, layer)
    return utils.publish_style(gs, layer, style, sld_body, is_preview=is_preview)


@transaction.atomic
def update_style(json_data, layer, gs, style, config, is_preview=False):
    is_default = utils.set_default_style(layer, gs, style=style, is_preview=is_preview,
                                         is_default=json_data.get('is_default', False))
    style.title = json_data.get('title')
    style.minscale = -1
    style.maxscale = -1
    style.is_default = is_default
    style.type = 'MS'
    style.options = json.dumps(config)
    style.save()
    for ru in Rule.objects.filter(style=style):
        Symbolizer.objects.filter(rule=ru).delete()
        ru.delete()
    _save_rules(style, config)
    sld_body = _build_sld(style, layer)
    if is_preview:
        return style if gs.createOverwrittenStyle(style.name, sld_body, True) else None
    if gs.updateStyle(layer, style.name, sld_body):
        gs.setLayerStyle(layer, style.name, style.is_default)
        return style
    if utils.reset_geoserver_style(gs, layer, style):
        gs.setLayerStyle(layer, style.name, style.is_default)
        return style
    return None


def import_config(style, layer, gs, raw_config):
    '''
    Tras importar un SLD descargado de un estilo MS (services.sld_import): lo convierte en un estilo
    MS con su configuración. Si no vale en esta instalación (p. ej. no existen las capas de los otros
    niveles), queda el estilo importado con las clases de la propia capa, visible a todas las escalas.
    '''
    try:
        config = multiscale.normalize(raw_config)
        multiscale.resolve(None, layer, config)
        multiscale.self_breaks(layer, config)
    except multiscale.AggregationError as e:
        logger.warning('Importar SLD: las coropletas multiescala no se pueden recrear en la capa %s: %s', layer.name, e)
        Rule.objects.filter(style=style).update(minscale=-1, maxscale=-1)
        sld_body = sld_builder.build_sld(layer, style)
        if gs.updateStyle(layer, style.name, sld_body):
            gs.setLayerStyle(layer, style.name, style.is_default)
        return False
    json_data = {'title': style.title, 'is_default': style.is_default}
    return bool(update_style(json_data, layer, gs, style, config))
