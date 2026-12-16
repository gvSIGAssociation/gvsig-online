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
@author: Javi Rodrigo <jrodrigo@scolab.es>
'''

from .models import Rule as ModelRule, Symbolizer as ModelSymbolizer, ColorMapEntry as ModelColorMapEntry, \
    symbolizers_with_children
from gvsigol_symbology.sld import StyledLayerDescriptor, PointSymbolizer, LineSymbolizer, PolygonSymbolizer, TextSymbolizer, \
    Graphic, Mark, Fill, Stroke, Label, Font, Halo, RasterSymbolizer, ColorMap, ExternalGraphic, Filter, PropertyCriterion, \
    Geometry, Function, LabelPlacement, LinePlacement, PointPlacement, AnchorPoint, SLDNode, SLDNode, like_pattern
import logging
from . import utils
from . import label_options, label_sld, symbol_options, symbol_sld
import json
import sys
import re

LOG = logging.getLogger('gvsigol')

CDATA_pattern_ = re.compile(r"<!\[CDATA\[.*?\]\]>", re.DOTALL)

Validate_simpletypes_ = True
if sys.version_info.major == 2:
    BaseStrType_ = str
else:
    BaseStrType_ = str
    
def parse_sld(file):
    sld_object = StyledLayerDescriptor(file)
    return sld_object

def build_sld(layer, style, single_symbol = False):
    field_geom = 'wkb_geometry' #get_layer_geom_field(layer)
    style_layer_descriptor = StyledLayerDescriptor()
    named_layer = style_layer_descriptor.create_namedlayer(layer.name)
    user_style = named_layer.create_userstyle(style.name, style.title)
    feature_type_style = user_style.create_featuretypestyle()
    #if style.type == 'CP':
    #    tr = feature_type_style.create_transformation()
    
    # Orden del editor (sin order_by salían en el orden físico de la tabla, que cambia al editar)
    rules = list(ModelRule.objects.filter(style=style).order_by('order', 'id'))
    # La geometría de la capa no cambia entre reglas: se consulta una sola vez
    # (antes se abría una conexión a PostGIS por cada regla).
    field_geom = None
    groups = [rules]
    style_nodes = [feature_type_style]
    group_types = None
    cluster_prefix = 'agcluster_'
    if style.type == 'AG' and any((r.name or '').startswith(cluster_prefix) for r in rules):
        # Agrupación por áreas con agrupación de puntos: las reglas agcluster_ van en el primer
        # FeatureTypeStyle (el que recibe la transformación gs:PointStacker) y se dibujan como
        # las de «Puntos agrupados»; los puntos sueltos, en otro.
        groups = [[r for r in rules if (r.name or '').startswith(cluster_prefix)],
                  [r for r in rules if not (r.name or '').startswith(cluster_prefix)]]
        group_types = ['CP', 'AG']
        style_nodes.append(_extra_feature_type_style(user_style))
    elif any(_is_else_filter(r.filter) for r in rules):
        groups = [
            [r for r in rules if not (r.name or '').endswith('_text')],
            [r for r in rules if (r.name or '').endswith('_text')],
        ]
        groups = [group for group in groups if group]
        while len(style_nodes) < len(groups):
            style_nodes.append(_extra_feature_type_style(user_style))
    tops = between_tops(rules)
    for index, (feature_style, group) in enumerate(zip(style_nodes, groups)):
        group_type = group_types[index] if group_types else style.type
        for r in group:
            symbolizers = symbolizers_with_children(ModelSymbolizer.objects.filter(rule=r).order_by('-order'))
            if field_geom is None:
                field_geom = utils.get_geometry_field(layer)
            create_rule(r, symbolizers, feature_style, field_geom, group_type, tops=tops)
    
    sld_body = style_layer_descriptor.as_sld(True)
    stacker = (style.type == 'CP' and not single_symbol) or (group_types is not None)
    cell_size = 30
    if group_types is not None:
        try:
            levels = json.loads(style.options or '{}').get('levels') or []
            cell_size = int(next((l.get('cell_size') for l in levels if l.get('type') == 'cluster'), None) or 30)
        except (TypeError, ValueError):
            cell_size = 30
    if stacker:
        transform = b"""<sld:FeatureTypeStyle>
                        <sld:Transformation>
                            <ogc:Function name="gs:PointStacker">
                                <ogc:Function name="parameter">
                                    <ogc:Literal>data</ogc:Literal>
                                </ogc:Function>
                                <ogc:Function name="parameter">
                                    <ogc:Literal>cellSize</ogc:Literal>
                                    <ogc:Literal>__CELL_SIZE__</ogc:Literal>
                                </ogc:Function>
                                <ogc:Function name="parameter">
                                    <ogc:Literal>outputBBOX</ogc:Literal>
                                    <ogc:Function name="env">
                                        <ogc:Literal>wms_bbox</ogc:Literal>
                                    </ogc:Function>
                                </ogc:Function>
                                <ogc:Function name="parameter">
                                    <ogc:Literal>outputWidth</ogc:Literal>
                                    <ogc:Function name="env">
                                        <ogc:Literal>wms_width</ogc:Literal>
                                    </ogc:Function>
                                </ogc:Function>
                                <ogc:Function name="parameter">
                                    <ogc:Literal>outputHeight</ogc:Literal>
                                    <ogc:Function name="env">
                                       <ogc:Literal>wms_height</ogc:Literal>
                                    </ogc:Function>
                                </ogc:Function>
                                <ogc:Function name="parameter">
                                    <ogc:Literal>preserveLocation</ogc:Literal>
                                    <ogc:Literal>Superimposed</ogc:Literal>
                                </ogc:Function>
                            </ogc:Function>
                       </sld:Transformation>"""
        transform = transform.replace(b'__CELL_SIZE__', str(cell_size).encode('ascii'))
        sld_body = sld_body.replace(b'<sld:FeatureTypeStyle>', transform, 1)

    return sld_body

def build_library_symbol(rule, ignore_options=False):
    '''
    SLD de un símbolo de biblioteca. ignore_options=True genera los simbolizadores nuevos como
    clásicos (forma, colores y guiones básicos), para exportar bibliotecas que puedan importar
    las versiones anteriores de gvSIG Online.
    '''
    style_layer_descriptor = StyledLayerDescriptor()
    named_layer = style_layer_descriptor.create_namedlayer(rule.name)
    user_style = named_layer.create_userstyle(rule.name, rule.name)
    feature_type_style = user_style.create_featuretypestyle()

    symbolizers = symbolizers_with_children(ModelSymbolizer.objects.filter(rule=rule).order_by('-order'))
    create_rule(rule, symbolizers, feature_type_style, ignore_options=ignore_options)
    
    sld_body = style_layer_descriptor.as_sld(True)
    
    return sld_body

def _make_null_filter(rule, field, negated=False):
    # El filtro OGC no tiene «no es nulo»: es Not alrededor de PropertyIsNull.
    f = Filter(rule)
    f.PropertyIsNull = PropertyCriterion(f, 'PropertyIsNull')
    f.PropertyIsNull.PropertyName = field
    if negated:
        prop = f._node[0]
        f._node.remove(prop)
        not_elem = f._node.makeelement('{%s}Not' % SLDNode._nsmap['ogc'], nsmap=SLDNode._nsmap)
        not_elem.append(prop)
        f._node.append(not_elem)
    return f


def get_operation_symbol(op):
    operation = None
    if op == 'is_equal_to':
        operation = '=='
    elif op == 'is_less_than_or_equal_to':
        operation = '<='
    elif op == 'is_less_than':
        # Antes devolvía '>' (PropertyIsGreaterThan) en filtros de una sola condición,
        # distinto de la previsualización del editor y del conversor Mapbox. Los estilos
        # ya publicados se regeneran con: manage.py regenerate_symbology_sld --less-than
        operation = '<'
    elif op == 'is_greater_than_or_equal_to':
        operation = '>='
    elif op == 'is_greater_than':
        operation = '>'
    elif op == 'is_not_equal':
        operation = '!='
    elif op == 'is_like':
        operation = '%'
    elif op == 'is_null':
        operation = 'IS NULL'
    
    return operation

def get_operation_name(op):
    operation = None
    if op == 'is_equal_to':
        operation = 'PropertyIsEqualTo'
    elif op == 'is_less_than_or_equal_to':
        operation = 'PropertyIsLessThanOrEqualTo'
    elif op == 'is_less_than':
        operation = 'PropertyIsLessThan'
    elif op == 'is_greater_than_or_equal_to':
        operation = 'PropertyIsGreaterThanOrEqualTo'
    elif op == 'is_greater_than':
        operation = 'PropertyIsGreaterThan'
    elif op == 'is_not_equal':
        operation = 'PropertyIsNotEqualTo'
    elif op == 'is_like':
        operation = 'PropertyIsLike'
    elif op == 'is_null':
        operation = 'PropertyIsNull'
    
    return operation

def get_filter_section(f, op):
    if op == 'is_equal_to':
        return f.PropertyIsEqualTo
    elif op == 'is_less_than_or_equal_to':
        return f.PropertyIsLessThanOrEqualTo
    elif op == 'is_less_than':
        return f.PropertyIsLessThan
    elif op == 'is_greater_than_or_equal_to':
        return f.PropertyIsGreaterThanOrEqualTo
    elif op == 'is_greater_than':
        return f.PropertyIsGreaterThan
    elif op == 'is_not_equal':
        return f.PropertyIsNotEqualTo
    elif op == 'is_like':
        return f.PropertyIsLike
    elif op == 'is_null':
        return f.PropertyIsNull
    
    return f

def _property_is_null_filter(rule, field, negated=False):
    """Filtro «es nulo». Con negated, «no es nulo»: ogc:Not alrededor de PropertyIsNull.

    El filtro OGC no tiene PropertyIsNotNull. GeoServer resuelve la negación.
    """
    f = Filter(rule)
    criterion = PropertyCriterion(f, 'PropertyIsNull')
    criterion.PropertyName = field
    if negated:
        prop = f._node[0]
        f._node.remove(prop)
        not_elem = f._node.makeelement('{%s}Not' % SLDNode._nsmap['ogc'], nsmap=SLDNode._nsmap)
        not_elem.append(prop)
        f._node.append(not_elem)
    return f


def _filter_literal(operation, value):
    '''Valor del filtro: en «Contiene», %valor% (antes el usuario tenía que escribir los comodines).'''
    return like_pattern(value) if operation == 'is_like' else value


def between_tops(rules):
    '''Por campo, el máximo de los intervalos (is_between) de las reglas.

    Las clases de «Intervalos» comparten extremos (el máximo de una es el mínimo de la siguiente):
    con [mín, máx] en todas, un valor justo en el límite cumplía dos reglas y se pintaba dos veces.
    Ahora cada clase es [mín, máx) salvo la que llega al máximo, que es [mín, máx].
    '''
    tops = {}
    for r in rules:
        f = _between_filter(getattr(r, 'filter', None))
        if f is None:
            continue
        try:
            top = float(f.get('value2'))
        except (TypeError, ValueError):
            continue
        field = f.get('field')
        if field not in tops or top > tops[field]:
            tops[field] = top
    return tops


def _between_filter(raw):
    try:
        f = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if isinstance(f, dict) and f.get('operation') == 'is_between':
        return f
    return None


def between_upper_inclusive(f, tops):
    '''¿El máximo del intervalo f entra en la clase? Sí si no se sabe (tops None) o es el último.'''
    if not tops:
        return True
    top = tops.get(f.get('field'))
    try:
        return top is None or float(f.get('value2')) >= top
    except (TypeError, ValueError):
        return True


def build_complex_filter(filters, rule):
    complex_filter = None
    operator = None
    for item in filters:
        if item.get('type') == 'expression':
            operation = item.get('operation')
            if operation == 'is_null' or operation == 'is_not_null':
                f = _property_is_null_filter(rule, item.get('field'), operation == 'is_not_null')
            else:
                f = Filter(rule)
                filter_op = get_filter_section(f, operation)
                if get_operation_name(operation) is None or not item.get('field'):
                    # Condición incompleta (sin campo u operación): antes TypeError ('ogc:' + None) y la
                    # vista previa o el guardado fallaban sin explicación. El editor ya no deja enviarla.
                    LOG.warning('Expresión incompleta ignorada: %s', item)
                    continue
                filter_op = PropertyCriterion(f, get_operation_name(operation))
                filter_op.PropertyName = item.get('field')
                filter_op.Literal = _filter_literal(operation, item.get('value'))
            
            if complex_filter == None:
                complex_filter = f
            else:
                if operator == 'and':
                    complex_filter = complex_filter + f
                elif operator == 'or':
                    complex_filter = complex_filter | f
        
        elif item.get('type') == 'and':
            operator = 'and'
        elif item.get('type') == 'or':
            operator = 'or'
                
    return complex_filter
        

def _new_geometry_symbolizer(s):
    '''(simbolizador hijo, opciones) si es una marca, línea o polígono con opciones; si no, None.'''
    for attr in ('marksymbolizer', 'linesymbolizer', 'polygonsymbolizer'):
        if hasattr(s, attr):
            child = getattr(s, attr)
            options = symbol_options.of(child)
            return (child, options) if options is not None else None
    return None


# style_type va en quinta posición (build_sld lo pasa así, r10287); ignore_options, siempre por nombre
def _is_else_filter(raw):
    """True si el JSON de la regla es la clase «resto de valores»."""
    if not raw:
        return False
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return False
    if isinstance(data, list):
        return len(data) == 1 and _is_else_filter(data[0])
    if isinstance(data, dict):
        return data.get('operation') == 'else' or data.get('type') == 'else'
    return False


def _extra_feature_type_style(user_style):
    """Segundo FeatureTypeStyle. El constructor de la librería siempre envuelve el primero."""
    elem = user_style._node.makeelement(
        '{%s}FeatureTypeStyle' % SLDNode._nsmap['sld'], nsmap=SLDNode._nsmap)
    user_style._node.append(elem)
    from gvsigol_symbology.sld import FeatureTypeStyle
    style = FeatureTypeStyle.__new__(FeatureTypeStyle)
    style._node = elem
    style._parent = user_style
    return style


def create_rule(r, symbolizers, feature_type_style, geom_field=None, style_type=None, ignore_options=False,
                tops=None):
    min_scale_denominator = None
    max_scale_denominator = None
    if r.minscale is not None and r.minscale > 0:
        min_scale_denominator = r.minscale
    if r.maxscale is not None and r.maxscale > 0:
        # 0 es «sin límite» (como scale_range y el visor): MaxScaleDenominator=0 ocultaba la regla
        max_scale_denominator = r.maxscale
        
    rule = feature_type_style.create_rule(
        r.title,
        MinScaleDenominator=min_scale_denominator, 
        MaxScaleDenominator=max_scale_denominator
    )
    # Nombre de la regla (primer hijo, como pide el esquema): GetLegendGraphic con RULE= lo
    # necesita para dar el icono de una sola clase (leyenda propia del visor)
    rule_name = (getattr(r, 'name', '') or '').strip()
    if rule_name:
        name_node = rule._node.makeelement('{%s}Name' % SLDNode._nsmap['sld'], nsmap=SLDNode._nsmap)
        name_node.text = rule_name
        rule._node.insert(0, name_node)

    if _is_else_filter(r.filter):
        rule.create_else_filter()
    elif r.filter != '':
        f = json.loads(r.filter)
        if f is not None:
            if isinstance(f, list):
                if len(f) == 1:
                    if f[0].get('operation') == 'is_null' or f[0].get('operation') == 'is_not_null':
                        rule.Filter = _property_is_null_filter(
                            rule, f[0].get('field'), f[0].get('operation') == 'is_not_null')
                    
                    else:
                        rule.create_filter(f[0].get('field'), get_operation_symbol(f[0].get('operation')),
                                           _filter_literal(f[0].get('operation'), f[0].get('value')))
                    
                elif len(f) >= 3:
                    complex_filter = build_complex_filter(f, rule)
                    if complex_filter is not None:
                        rule.Filter = complex_filter
            else:
                if f.get('operation') == 'is_between':
                    f1 = Filter(rule)
                    f1.PropertyIsGreaterThanOrEqualTo = PropertyCriterion(f1, 'PropertyIsGreaterThanOrEqualTo')
                    f1.PropertyIsGreaterThanOrEqualTo.PropertyName = f.get('field')
                    f1.PropertyIsGreaterThanOrEqualTo.Literal = str(f.get('value1'))
                    
                    f2 = Filter(rule)
                    upper = ('PropertyIsLessThanOrEqualTo' if between_upper_inclusive(f, tops)
                             else 'PropertyIsLessThan')
                    criterion = PropertyCriterion(f2, upper)
                    setattr(f2, upper, criterion)
                    criterion.PropertyName = f.get('field')
                    criterion.Literal = str(f.get('value2'))
                    
                    rule.Filter = f1 + f2 
                    
                else:
                    if f.get('operation') == 'is_null' or f.get('operation') == 'is_not_null':
                        rule.Filter = _property_is_null_filter(
                            rule, f.get('field'), f.get('operation') == 'is_not_null')
                    
                    else:
                        rule.create_filter(f.get('field'), get_operation_symbol(f.get('operation')),
                                           _filter_literal(f.get('operation'), f.get('value')))
    
    for s in symbolizers:
        geometry_symbolizer = None if ignore_options else _new_geometry_symbolizer(s)
        if geometry_symbolizer is not None:
            # Marca, línea o polígono nuevo (con opciones avanzadas): ver symbol_sld.py
            symbol_sld.build_symbolizer(rule, geometry_symbolizer[0], geometry_symbolizer[1], geom_field)

        elif hasattr(s, 'marksymbolizer'):
            symbolizer = PointSymbolizer(rule)
            gph = Graphic(symbolizer)
            mrk = Mark(gph)
            mrk.WellKnownName = s.marksymbolizer.well_known_name
            fill = Fill(mrk)
            fill.create_cssparameter('fill', s.marksymbolizer.fill)
            fill.create_cssparameter('fill-opacity', str(s.marksymbolizer.fill_opacity))
            stroke = Stroke(mrk)
            stroke.create_cssparameter('stroke', s.marksymbolizer.stroke)
            stroke.create_cssparameter('stroke-width', str(s.marksymbolizer.stroke_width))
            stroke.create_cssparameter('stroke-opacity', str(s.marksymbolizer.stroke_opacity))
            if str(s.marksymbolizer.stroke_dash_array) != 'none':
                stroke.create_cssparameter('stroke-dasharray', s.marksymbolizer.stroke_dash_array)
            gph.Opacity = str(s.marksymbolizer.opacity)
            gph.Size = str(s.marksymbolizer.size)
            gph.Rotation = str(s.marksymbolizer.rotation)
        
        elif hasattr(s, 'linesymbolizer'):
            symbolizer = LineSymbolizer(rule)
            stroke = Stroke(symbolizer)
            stroke.create_cssparameter('stroke', s.linesymbolizer.stroke)
            stroke.create_cssparameter('stroke-width', str(s.linesymbolizer.stroke_width))
            stroke.create_cssparameter('stroke-opacity', str(s.linesymbolizer.stroke_opacity))
            if str(s.linesymbolizer.stroke_dash_array) != 'none':
                stroke.create_cssparameter('stroke-dasharray', s.linesymbolizer.stroke_dash_array)
            
        elif hasattr(s, 'polygonsymbolizer'):
            symbolizer = PolygonSymbolizer(rule)
            fill = Fill(symbolizer)
            fill.create_cssparameter('fill', s.polygonsymbolizer.fill)
            fill.create_cssparameter('fill-opacity', str(s.polygonsymbolizer.fill_opacity))
            stroke = Stroke(symbolizer)
            stroke.create_cssparameter('stroke', s.polygonsymbolizer.stroke)
            stroke.create_cssparameter('stroke-width', str(s.polygonsymbolizer.stroke_width))
            stroke.create_cssparameter('stroke-opacity', str(s.polygonsymbolizer.stroke_opacity))
            if str(s.polygonsymbolizer.stroke_dash_array) != 'none':
                stroke.create_cssparameter('stroke-dasharray', s.polygonsymbolizer.stroke_dash_array)
            
        elif hasattr(s, 'externalgraphicsymbolizer'):
            symbolizer = PointSymbolizer(rule)
            gph = Graphic(symbolizer)
            gph.Size = str(s.externalgraphicsymbolizer.size)
            gph.Rotation = str(s.externalgraphicsymbolizer.rotation)
            gph.Opacity = str(s.externalgraphicsymbolizer.opacity)
            egph = ExternalGraphic(gph)
            egph.Format = s.externalgraphicsymbolizer.format
            egph.create_onlineresource(s.externalgraphicsymbolizer.online_resource)
            
        elif hasattr(s, 'textsymbolizer') and label_options.of(s.textsymbolizer) is not None:
            # Etiqueta nueva (con opciones avanzadas): ver label_sld.py
            label_sld.build_text_symbolizer(rule, s.textsymbolizer, geom_field, label_options.of(s.textsymbolizer))

        elif hasattr(s, 'textsymbolizer') and not (s.textsymbolizer.label or '').strip():
            # GeoServer rejects the whole style on an empty <ogc:PropertyName/>.
            pass

        elif hasattr(s, 'textsymbolizer'):
            symbolizer = TextSymbolizer(rule)
            if geom_field:
                if geom_field['field_type'] != 'MULTILINESTRING' and geom_field['field_type'] != 'LINESTRING' and geom_field['field_type'] != 'MULTIPOINT' and geom_field['field_type'] != 'POINT' and geom_field['field_name'] != '':
                    geometry = Geometry(symbolizer)
                    function = Function(geometry)
                    function.set_name('centroid')
                    function.PropertyName = geom_field['field_name']
            label = Label(symbolizer)
            label.PropertyName = s.textsymbolizer.label
            font = Font(symbolizer)
            font.create_cssparameter('font-family', s.textsymbolizer.font_family)
            font.create_cssparameter('font-size', str(s.textsymbolizer.font_size))
            font.create_cssparameter('font-style', s.textsymbolizer.font_style)
            font.create_cssparameter('font-weight', str(s.textsymbolizer.font_weight))

            if geom_field['field_type'] == 'MULTILINESTRING' or geom_field['field_type'] == 'LINESTRING':
                labelplacement = LabelPlacement(symbolizer)
                lineplacement = LinePlacement(labelplacement)
                lineplacement.PerpendicularOffset = str(15)
            else:
                labelplacement = LabelPlacement(symbolizer)
                pointplacement = PointPlacement(labelplacement)
                anchorpoint = AnchorPoint(pointplacement)
                if geom_field['field_type'] == 'POINT' or geom_field['field_type'] == 'MULTIPOINT':
                    if style_type == 'CP':
                        anchorpoint.AnchorPointY = str(s.textsymbolizer.anchor_point_y)
                    else:
                        anchorpoint.AnchorPointY = "-1.5"
                else:
                    #anchorpoint.AnchorPointY = str(s.textsymbolizer.anchor_point_y)
                    anchorpoint.AnchorPointY = "0.8"

                anchorpoint.AnchorPointX = str(s.textsymbolizer.anchor_point_x)
            halo = Halo(symbolizer)
            halo.Radius = str(s.textsymbolizer.halo_radius)
            halo_fill = Fill(halo)
            halo_fill.create_cssparameter('fill', s.textsymbolizer.halo_fill)
            halo_fill.create_cssparameter('fill-opacity', str(s.textsymbolizer.halo_fill_opacity))
            fill = Fill(symbolizer)
            fill.create_cssparameter('fill', s.textsymbolizer.fill)
            fill.create_cssparameter('fill-opacity', str(s.textsymbolizer.fill_opacity))

            symbolizer.create_vendoroption('conflictResolution', 'true')
            symbolizer.create_vendoroption('autoWrap', '120')
            symbolizer.create_vendoroption('spaceAround', '0')
            symbolizer.create_vendoroption('polygonAlign', 'mbr')
            # partials=false: en las teselas WMS una etiqueta que cruza el borde no se pinta
            # (antes salía cortada y se pisaba con las de la tesela vecina)
            symbolizer.create_vendoroption('partials', 'false')
            
            if geom_field['field_type'] == 'MULTILINESTRING' or geom_field['field_type'] == 'LINESTRING':
                symbolizer.create_vendoroption('group', 'yes')
                symbolizer.create_vendoroption('forceLeftToRight', 'true')
                
        elif hasattr(s, 'rastersymbolizer'):
            symbolizer = RasterSymbolizer(rule)
            color_map = ColorMap(symbolizer)
            cmap_type = 'ramp'
            if s.rastersymbolizer.color_map and s.rastersymbolizer.color_map.type:
                cmap_type = s.rastersymbolizer.color_map.type
            color_map._node.set('type', cmap_type)
            
            entries = ModelColorMapEntry.objects.filter(color_map=s.rastersymbolizer.color_map).order_by('order')
            if entries is not None:
                for e in entries:
                    color_map.create_colormapentry(e.color, str(e.quantity), e.label, str(e.opacity))
    # Labeling is stored as a dedicated rule (name ends with "_text"). Keep it
    # on the map but exclude it from GetLegendGraphic so field names used as
    # rule titles (e.g. ogc_fid) do not appear in the viewer legend.
    rule_name = getattr(r, 'name', '') or ''
    only_text = bool(symbolizers) and all(hasattr(s, 'textsymbolizer') for s in symbolizers)
    if rule_name.endswith('_text') or only_text:
        rule.create_vendoroption('inclusion', 'mapOnly')
