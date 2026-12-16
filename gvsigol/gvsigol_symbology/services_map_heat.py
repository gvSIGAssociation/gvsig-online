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

'''
@author: Mehdi Jelassia <mjelassia@scolab.es>
'''

import re

from django.db import transaction
from . import conf_builder
from .models import Style, StyleLayer
from . import utils

_FIXED_GEOMETRY = re.compile(r'(<(?:sld:)?Geometry>\s*<ogc:PropertyName>)wkb_geometry(</ogc:PropertyName>)')


def _with_layer_geometry(sld, layer):
    '''El editor pone siempre wkb_geometry como geometría del RasterSymbolizer: en capas cuya columna
    se llama de otra forma (geom...) se sustituye por la real. Si no se puede saber, se deja.'''
    if not sld or 'wkb_geometry' not in sld:
        return sld
    try:
        geom = utils.get_geometry_field(layer)  # {'field_name', 'field_type'} o '' si no la encuentra
    except Exception:
        return sld
    geom_field = geom.get('field_name') if isinstance(geom, dict) else None
    if not geom_field or geom_field == 'wkb_geometry':
        return sld
    return _FIXED_GEOMETRY.sub(lambda m: m.group(1) + geom_field + m.group(2), sld)


@transaction.atomic
def create_style(style_name, style_title, is_default, sld, layer, gs, is_preview=False):
    if is_preview:
        style_name = style_name + '__tmp'
    claimed = utils.begin_style_creation(gs, style_name, layer)
    if claimed is False:
        return None
    if claimed is not None:
        return claimed
    is_default = utils.resolve_is_default(layer, is_default, is_preview)
    sld = _with_layer_geometry(sld, layer)

    style = Style(
        name = style_name,
        title = style_title,
        is_default = is_default,
        minscale = -1,
        maxscale = -1,
        type = 'MC',
        sld = sld
    )
    style.save()

    if not is_preview:
        legend_path = utils.check_custom_legend_path()
        legend_name = style.name + ".png"
        legend_url = utils.generate_heatmap_legend_from_sld(legend_path, sld, legend_name)
        if legend_url:
            style.has_custom_legend = True
            style.custom_legend_url = legend_url
            style.save(update_fields=['has_custom_legend', 'custom_legend_url'])

    style_layer = StyleLayer(
        style = style,
        layer = layer
    )
    style_layer.save()

    sld_body = utils.encode_xml(sld)
    return utils.publish_style(gs, layer, style, sld_body, is_preview=is_preview)

@transaction.atomic
def update_style(style_title, is_default, sld, layer, gs, style, is_preview=False):
    is_default = utils.set_default_style(layer, gs, style=style, is_preview=is_preview, is_default=is_default)
    sld = _with_layer_geometry(sld, layer)

    style.sld = sld
    style.title = style_title
    style.is_default = is_default
    style.save()

    if not is_preview:
        legend_path = utils.check_custom_legend_path()
        legend_name = style.name + ".png"
        legend_url = utils.generate_heatmap_legend_from_sld(legend_path, sld, legend_name)
        style.has_custom_legend = bool(legend_url)
        style.custom_legend_url = legend_url if legend_url else None
        style.save(update_fields=['has_custom_legend', 'custom_legend_url'])

    sld_body = utils.encode_xml(sld)

    # GeoServer falla -> se deshace el guardado (BD como estaba) y se devuelve None
    return utils.publish_style_update(gs, layer, style, sld_body, is_preview=is_preview)


def get_conf(request, layer_id):
    return conf_builder.build_vector_conf(request, layer_id, alphanumeric_list=False, json_numeric=True, ramp_libraries=True)
