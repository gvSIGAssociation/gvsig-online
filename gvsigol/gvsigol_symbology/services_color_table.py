# -*- coding: utf-8 -*-

'''
    gvSIG Online.
    Copyright (C) 2010-2017 SCOLAB.

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU Affero General Public License as
    published by the Free Software Foundation, either version 3 of the
    License, or (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU Affero General Public License for more details.

    You should have received a copy of the GNU Affero General Public License
    along with this program.  If not, see <http://www.gnu.org/licenses/>.
'''
from django.db import transaction
from doctest import master

'''
@author: Javi Rodrigo <jrodrigo@scolab.es>
'''

from .models import ColorMap, ColorMapEntry, Library, Style, StyleLayer, Rule, Symbolizer, RasterSymbolizer
from gvsigol import settings
from gvsigol_services import geographic_servers

from gvsigol_services.models import Layer, Datastore, Workspace
from gvsigol_core import utils as core_utils
from . import utils, sld_builder
import string
import random
import json

def _scale(value):
    """Denominador de escala del formulario: número >= 0, o -1 (sin límite) si va vacío o no vale."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return -1
    return number if number >= 0 else -1


def _scales(json_data, json_rule):
    """(minscale, maxscale) del estilo y de su única regla.

    Los campos «escala mínima/máxima» del formulario son los del estilo y se copian a la regla. Antes
    el navegador no los enviaba: el alta no los guardaba en el estilo y la edición ponía None, así
    que al reabrir salían vacíos aunque la regla siguiera limitada. Si no llegan (JS antiguo en
    caché), se usan los de la regla.
    """
    minscale = _scale(json_data['minscale'] if 'minscale' in json_data else json_rule.get('minscale'))
    maxscale = _scale(json_data['maxscale'] if 'maxscale' in json_data else json_rule.get('maxscale'))
    return minscale, maxscale


@transaction.atomic
def create_style(request, json_data, layer, gs, is_preview=False, has_custom_legend=None):
    name = json_data.get('name')
    if is_preview:
        name = name + '__tmp'
    claimed = utils.begin_style_creation(gs, name, layer)
    if claimed is False:
        return None
    if claimed is not None:
        return claimed
    is_default = json_data.get('is_default', False)
    is_default = utils.resolve_is_default(layer, is_default, is_preview)
        
    json_rule = json_data.get('rule')
    minscale, maxscale = _scales(json_data, json_rule)
    style = Style(
        name = name,
        title = json_data.get('title'),
        is_default = is_default,
        type = 'CT',
        minscale = minscale,
        maxscale = maxscale,
    )
    
    if has_custom_legend == 'true':
        style.has_custom_legend = True
        legend_name = 'legend_' + ''.join(random.choice(string.ascii_uppercase) for i in range(6)) + '.png'
        legend_path = utils.check_custom_legend_path()
        style.custom_legend_url = utils.save_custom_legend(legend_path, request.FILES['file'], legend_name)
        
    else:
        style.has_custom_legend = False
        
    style.save()
    style_layer = StyleLayer(
        style = style,
        layer = layer
    )
    style_layer.save()
    
    filter_text = ""
    if json_rule.get('filter').__len__() != 0:
        filter_text = str(json.dumps(json_rule.get('filter')))
        
    rule = Rule(
        style = style,
        name = json_rule.get('name'),
        title = json_rule.get('title'),
        abstract = "",
        filter = filter_text,
        minscale = minscale,
        maxscale = maxscale,
        order = json_rule.get('order')
    )
    rule.save()
    
    color_map = ColorMap(
        type = 'ramp',
        extended = False
    )
    color_map.save()
    
    symbolizer = RasterSymbolizer(
        rule = rule,
        color_map = color_map,
        order = 0,
        opacity = 1.0           
    )
    symbolizer.save()
    
    color_map_entry_list = []
    for entry in json_data.get('entries'): 
        json_entry = json.loads(entry.get('json'))
        color_map_entry = ColorMapEntry(
            color_map = color_map,
            order = int(json_entry.get('order')),
            color = json_entry.get('color'),
            quantity = json_entry.get('quantity'),
            label = json_entry.get('label'),
            opacity = json_entry.get('opacity')                
        )
        color_map_entry_list.append(color_map_entry)
    
    order = 0
    color_map_entry_list = sorted(color_map_entry_list, key=lambda color_map_entry: float(color_map_entry.quantity))
    for cme in color_map_entry_list:
        cme.order = order
        cme.save()
        order = order + 1
         
    sld_body = sld_builder.build_sld(layer, style)
    return utils.publish_style(gs, layer, style, sld_body, is_preview=is_preview, overwrite=True)

@transaction.atomic
def update_style(request, json_data, layer, gs, style, is_preview=False, has_custom_legend=None):   
    is_default = json_data.get('is_default', False)
    is_default = utils.set_default_style(layer, gs, style=style, is_preview=is_preview, is_default=is_default)

    if has_custom_legend == 'true':
        style.has_custom_legend = True
        legend_name = 'legend_' + ''.join(random.choice(string.ascii_uppercase) for i in range(6)) + '.png'
        legend_path = utils.check_custom_legend_path()
        if 'file' in request.FILES:
            style.custom_legend_url = utils.save_custom_legend(legend_path, request.FILES['file'], legend_name)
        
    else:
        style.has_custom_legend = False
        
    json_rule = json_data.get('rule')
    minscale, maxscale = _scales(json_data, json_rule)
    style.title = json_data.get('title')
    style.minscale = minscale
    style.maxscale = maxscale
    style.is_default = is_default
    style.save()
        
    filter_text = ""
    if json_rule.get('filter').__len__() != 0:
        filter_text = str(json.dumps(json_rule.get('filter')))
    
    # Reglas anteriores con su ColorMap: el RasterSymbolizer cuelga del ColorMap (OneToOne), así que
    # borrar la regla no lo borraba y cada guardado o vista previa dejaba un ColorMap con sus entradas
    old_rules = Rule.objects.filter(style=style)
    old_maps = list(RasterSymbolizer.objects.filter(rule__in=old_rules, color_map__isnull=False)
                    .values_list('color_map_id', flat=True))
    old_rules.delete()
    ColorMap.objects.filter(id__in=old_maps).delete()
    
    rule = Rule(
        style = style,
        name = json_rule.get('name'),
        title = json_rule.get('title'),
        abstract = '',
        filter = filter_text,
        minscale = minscale,
        maxscale = maxscale,
        order = json_rule.get('order')
    )
    rule.save()
        
    color_map = ColorMap(
        type = 'ramp',
        extended = False
    )
    color_map.save()
    
    symbolizer = RasterSymbolizer(
        rule = rule,
        color_map = color_map,
        order = 0,
        opacity = 1.0           
    )
    symbolizer.save()
    
    color_map_entry_list = []
    for entry in json_data.get('entries'): 
        json_entry = json.loads(entry.get('json'))
        color_map_entry = ColorMapEntry(
            color_map = color_map,
            order = int(json_entry.get('order')),
            color = json_entry.get('color'),
            quantity = json_entry.get('quantity'),
            label = json_entry.get('label'),
            opacity = json_entry.get('opacity')                
        )
        
        color_map_entry_list.append(color_map_entry)
    
    order = 0
    color_map_entry_list = sorted(color_map_entry_list, key=lambda color_map_entry: float(color_map_entry.quantity))
    for cme in color_map_entry_list:
        cme.order = order
        cme.save()
        order = order + 1
    
    sld_body = sld_builder.build_sld(layer, style)

    # GeoServer falla -> se deshace el guardado (BD como estaba) y se devuelve None
    return utils.publish_style_update(gs, layer, style, sld_body, is_preview=is_preview)

def get_conf(request, layer_id):
    layer = Layer.objects.get(id=int(layer_id))
    datastore = Datastore.objects.get(id=layer.datastore_id)
    workspace = Workspace.objects.get(id=datastore.workspace_id)
    gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id) 
    index = utils.get_next_index(layer)
    (ds_type, resource) = gs.getResourceInfo(workspace.name, datastore, layer.name, "json")

    layer_url = core_utils.get_wms_url(workspace)
    layer_wfs_url = core_utils.get_wfs_url(workspace)
    
    preview_url = workspace.server.frontend_url + '/wms?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_polygon'
    if preview_url.startswith(settings.BASE_URL + '/'):
        preview_url = preview_url.replace(settings.BASE_URL, '')         
    conf = {
        'layer_id': layer_id,
        'layer_url': layer_url,
        'layer_wfs_url': layer_wfs_url,
        'layer_name': workspace.name + ':' + layer.name,
        'style_name': workspace.name + '_' + layer.name + '_' + str(index),
        'libraries': Library.objects.all(),
        'supported_crs': utils.json_for_script(core_utils.get_supported_crs()),
        'extent': utils.json_for_script(resource.get('coverage').get('nativeBoundingBox')),
        'extent_epsg': resource.get('coverage').get('grid').get('crs'),
        'preview_url': preview_url
    }    
    utils.set_auth_settings(request, conf)
    return conf
