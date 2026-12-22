# -*- coding: utf-8 -*-

'''
    gvSIG Online.
    Copyright (C) 2010-2024 SCOLAB.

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

@author: Conversor SLD a Mapbox GL Style
'''

import json
import math
import logging
import xml.etree.ElementTree as ET
import re
from urllib.parse import quote
import requests

from gvsigol_symbology.models import (
    Style, StyleLayer, Rule, 
    MarkSymbolizer, LineSymbolizer, PolygonSymbolizer, 
    TextSymbolizer, ExternalGraphicSymbolizer, RasterSymbolizer,
    ColorMap, ColorMapEntry
)
from gvsigol_services.models import Layer
from gvsigol import settings
from gvsigol_symbology import symbol_options
from .mapbox_symbol_converter import (dash_in_width_units, convert_new_geometry_symbolizer,
                                      icons_for as new_symbol_icons)

logger = logging.getLogger(__name__)


def hex_to_rgba(hex_color, opacity=1.0):
    """
    Convierte color hexadecimal a formato RGB/Hex de Mapbox.
    NUNCA retorna rgba(), sino rgb() o #hex según el caso.
    
    Args:
        hex_color: Color en formato hexadecimal (#RRGGBB)
        opacity: Opacidad (0.0 a 1.0) - NO se incluye en el string retornado
    
    Returns:
        str: Color en formato "rgb(r, g, b)" o "#RRGGBB"
        
    Nota: La opacidad debe manejarse por separado en las propiedades *-opacity
    """
    if not hex_color:
        return None
    
    hex_color = hex_color.lstrip('#')
    if len(hex_color) == 6:
        r, g, b = tuple(int(hex_color[i:i+2], 16) for i in (0, 2, 4))
        # Siempre retornar rgb() para consistencia
        return f"rgb({r}, {g}, {b})"
    return hex_color


def parse_dash_array(dash_array_str):
    """Convierte stroke-dasharray de SLD a formato Mapbox."""
    if not dash_array_str or dash_array_str.strip() == '':
        return None
    
    try:
        parts = dash_array_str.replace(',', ' ').split()
        return [float(p) for p in parts if p]
    except:
        return None


def build_tile_url(layer, workspace):
    """
    Construye la URL correcta para tiles MVT según la configuración de la capa.
    
    Args:
        layer: Objeto Layer de Django
        workspace: Objeto Workspace de Django
    
    Returns:
        str: URL con placeholders {z}, {x}, {y} o {-y} según corresponda
    
    Lógica:
        - Si vector_tile=True y cached=True → GWC (usa {-y} invertido)
        - Si solo vector_tile=True → WMS-MVT (usa {y} estándar)
    """
    if not layer.vector_tile:
        return None
    
    # Obtener URL base del servidor (sin el BASE_URL)
    server_url = workspace.server.frontend_url.replace(settings.BASE_URL, '')
    layer_name = f"{workspace.name}:{layer.name}"
    
    # GWC: vector_tile=True y cached=True
    if layer.cached:
        # GeoWebCache usa TMS con coordenada Y invertida {-y}
        # Formato: /gwc/service/tms/1.0.0/workspace:layer@EPSG:3857@pbf/{z}/{x}/{-y}.pbf
        tile_url = (
            f"{server_url}/gwc/service/tms/1.0.0/"
            f"{quote(layer_name, safe='')}@EPSG%3A3857@pbf/"
            f"{{z}}/{{x}}/{{-y}}.pbf"
        )
    else:
        # WMS-MVT: solo vector_tile=True (sin caché)
        # Formato: /workspace/wms?SERVICE=WMS&REQUEST=GetTile&LAYERS=layer&FORMAT=application/vnd.mapbox-vector-tile&TILEMATRIXSET=EPSG:3857&TILEMATRIX=EPSG:3857:{z}&TILEROW={y}&TILECOL={x}
        tile_url = (
            f"{server_url}/{workspace.name}/wms?"
            f"SERVICE=WMS&REQUEST=GetTile&LAYERS={layer.name}&"
            f"FORMAT=application%2Fvnd.mapbox-vector-tile&"
            f"TILEMATRIXSET=EPSG%3A3857&"
            f"TILEMATRIX=EPSG%3A3857%3A{{z}}&"
            f"TILEROW={{y}}&TILECOL={{x}}"
        )
    
    return tile_url


def detect_source_layer_from_pbf(tile_url, workspace_name, layer_name):
    """
    Detecta el nombre real del source-layer parseando un tile PBF de ejemplo.
    
    Args:
        tile_url: URL del servicio de tiles con placeholders {z}, {x}, {y}
        workspace_name: Nombre del workspace
        layer_name: Nombre de la capa
    
    Returns:
        str: Nombre real del source-layer en el MVT, o fallback al layer_name
    
    El tile PBF contiene el nombre real de la capa, que puede ser diferente
    del nombre workspace:layer que usamos para la configuración.
    """
    # Construir URL para un tile de ejemplo (z=0, x=0, y=0)
    # Reemplazar los placeholders
    example_tile_url = tile_url.replace('{z}', '0').replace('{x}', '0').replace('{y}', '0').replace('{-y}', '0')
    
    # Si es una URL relativa, agregarle el host completo
    if example_tile_url.startswith('/'):
        # Intentar usar localhost o el BASE_URL configurado
        base = settings.BASE_URL if hasattr(settings, 'BASE_URL') else 'http://localhost:8080'
        example_tile_url = base + example_tile_url
    
    try:
        # Hacer petición HTTP para obtener el tile
        response = requests.get(example_tile_url, timeout=5)
        
        if response.status_code != 200:
            logger.warning(f"Failed to fetch tile from {example_tile_url}: HTTP {response.status_code}")
            return layer_name
        
        # Intentar parsear el PBF usando mapbox-vector-tile
        try:
            import mapbox_vector_tile
            
            # Decodificar el tile
            tile_data = mapbox_vector_tile.decode(response.content)
            
            # El tile_data es un diccionario donde las keys son los nombres de las capas
            if tile_data and len(tile_data) > 0:
                # Retornar el primer nombre de capa encontrado
                source_layer_name = list(tile_data.keys())[0]
                logger.info(f"Detected source-layer '{source_layer_name}' from PBF tile")
                return source_layer_name
        except ImportError:
            logger.warning("mapbox-vector-tile library not installed, cannot parse PBF. Using fallback.")
        except Exception as parse_error:
            logger.warning(f"Error parsing PBF tile: {parse_error}")
    
    except requests.exceptions.RequestException as e:
        logger.warning(f"Error fetching tile from {example_tile_url}: {e}")
    except Exception as e:
        logger.warning(f"Unexpected error detecting source-layer: {e}")
    
    # Fallback: usar el nombre de la capa sin el workspace
    return layer_name


def normalize_mapbox_style(mapbox_style, style_id=None):
    """
    Normaliza un estilo Mapbox GL para asegurar compatibilidad y consistencia.
    
    Operaciones:
    1. Convierte rgba() a rgb() + *-opacity en propiedades de paint
    2. Asegura IDs únicos para todas las capas
    3. Valida y limpia filtros Mapbox
    4. Elimina capas vacías sin paint ni layout útil
    
    Args:
        mapbox_style: Diccionario con el estilo Mapbox GL
        style_id: ID del estilo para generar sufijos únicos (opcional)
    
    Returns:
        dict: Estilo normalizado
    """
    if not mapbox_style or not isinstance(mapbox_style, dict):
        return mapbox_style
    
    if 'layers' not in mapbox_style:
        return mapbox_style
    
    normalized_layers = []
    layer_ids_seen = set()
    
    for idx, layer in enumerate(mapbox_style.get('layers', [])):
        if not isinstance(layer, dict):
            continue
        
        # 1. Asegurar ID único
        layer_id = layer.get('id', f'layer_{idx}')
        original_id = layer_id
        
        # Si el ID ya existe, añadir sufijo
        counter = 1
        while layer_id in layer_ids_seen:
            if style_id:
                layer_id = f"{original_id}_{style_id}_{counter}"
            else:
                layer_id = f"{original_id}_{counter}"
            counter += 1
        
        layer['id'] = layer_id
        layer_ids_seen.add(layer_id)
        
        # 2. Normalizar colores rgba() a rgb() + opacity en paint
        if 'paint' in layer and isinstance(layer['paint'], dict):
            paint = layer['paint']
            
            # Lista de propiedades de color que pueden tener rgba()
            color_properties = [
                'fill-color', 'line-color', 'text-color', 'text-halo-color',
                'circle-color', 'circle-stroke-color', 'fill-outline-color',
                'background-color', 'heatmap-color'
            ]
            
            for color_prop in color_properties:
                if color_prop in paint:
                    color_value = paint[color_prop]
                    
                    # Solo procesar si es un string con rgba()
                    if isinstance(color_value, str) and color_value.startswith('rgba('):
                        rgb, opacity = _extract_rgb_and_opacity(color_value)
                        if rgb and opacity is not None:
                            # Actualizar el color a rgb()
                            paint[color_prop] = rgb
                            
                            # Añadir la propiedad de opacity correspondiente
                            opacity_prop = color_prop.replace('-color', '-opacity')
                            
                            # Solo establecer opacity si no es 1.0 (totalmente opaco)
                            if opacity < 1.0:
                                paint[opacity_prop] = opacity
        
        # 3. Validar y limpiar filtros
        if 'filter' in layer:
            filter_value = layer['filter']
            
            # Eliminar filtros vacíos o inválidos
            if not filter_value or (isinstance(filter_value, list) and len(filter_value) == 0):
                del layer['filter']
            elif isinstance(filter_value, list):
                # Validar que el filtro tenga una estructura correcta
                if not _is_valid_mapbox_filter(filter_value):
                    logger.warning(f"Invalid filter in layer {layer_id}, removing: {filter_value}")
                    del layer['filter']
        
        # 4. Eliminar capas vacías (sin paint ni layout útil)
        has_paint = 'paint' in layer and layer['paint'] and len(layer['paint']) > 0
        has_useful_layout = 'layout' in layer and layer['layout'] and any(
            k != 'visibility' for k in layer['layout'].keys()
        )
        
        if has_paint or has_useful_layout:
            normalized_layers.append(layer)
        else:
            logger.debug(f"Removing empty layer: {layer_id}")
    
    mapbox_style['layers'] = normalized_layers
    return mapbox_style


def _extract_rgb_and_opacity(rgba_str):
    """
    Extrae el valor RGB y la opacidad de un string rgba().
    
    Args:
        rgba_str: String tipo "rgba(255, 0, 0, 0.5)"
    
    Returns:
        tuple: (rgb_str, opacity) ej: ("rgb(255, 0, 0)", 0.5) o (None, None)
    """
    try:
        # Patrón: rgba(R, G, B, A)
        match = re.match(r'rgba\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([\d.]+)\s*\)', rgba_str)
        if match:
            r, g, b, a = match.groups()
            rgb_str = f"rgb({r}, {g}, {b})"
            opacity = float(a)
            return rgb_str, opacity
    except Exception as e:
        logger.warning(f"Error extracting RGB and opacity from '{rgba_str}': {e}")
    
    return None, None


def _is_valid_mapbox_filter(filter_array):
    """
    Valida que un filtro Mapbox GL tenga una estructura básica correcta.
    
    Args:
        filter_array: Array del filtro Mapbox
    
    Returns:
        bool: True si es válido
    """
    if not isinstance(filter_array, list) or len(filter_array) == 0:
        return False
    
    # El primer elemento debe ser el operador
    operator = filter_array[0]
    if not isinstance(operator, str):
        return False
    
    # Operadores válidos básicos
    valid_operators = [
        '==', '!=', '>', '>=', '<', '<=',
        'in', '!in', 'has', '!has',
        'all', 'any', 'none',
        'match', 'case'
    ]
    
    # Si el operador no está en la lista, asumimos que es válido
    # (puede ser un operador más avanzado)
    return True


def prepare_mapbox_style_for_openlayers(mapbox_style, source_layer_name):
    """
    Prepara un estilo Mapbox GL para ser usado con ol-mapbox-style.
    
    Realiza los siguientes ajustes:
    1. Reemplaza "source-layer" en cada layer con el nombre real
    2. Elimina el campo "source" de cada layer (OpenLayers lo gestiona diferente)
    3. Limpia cualquier referencia a sources que no sea necesaria
    
    Args:
        mapbox_style: Diccionario con el estilo Mapbox GL
        source_layer_name: Nombre real del source-layer a usar
    
    Returns:
        dict: Estilo preparado para OpenLayers
    """
    if not mapbox_style or not isinstance(mapbox_style, dict):
        return mapbox_style
    
    # Trabajar con una copia para no modificar el original
    import copy
    style = copy.deepcopy(mapbox_style)
    
    # Procesar cada layer
    if 'layers' in style:
        for layer in style['layers']:
            # 1. Actualizar source-layer con el nombre real
            if 'source-layer' in layer:
                layer['source-layer'] = source_layer_name
            
            # 2. Eliminar el campo "source" (OpenLayers no lo usa de la misma forma)
            if 'source' in layer:
                del layer['source']
    
    # Eliminar el objeto "sources" si existe (ya lo eliminamos antes pero por si acaso)
    if 'sources' in style:
        del style['sources']
    
    return style


def equality_filter(prop, value):
    """
    Igualdad tolerante con el tipo, como GeoServer: el filtro guarda el valor como texto o
    como número según cómo lo haya leído el editor, y en el MVT el atributo puede venir con
    el otro tipo. Coincide si es igual tal cual, como texto o, si el valor es numérico, como
    número (5, "5" y "5.0" valen para un campo numérico con valor 5).
    """
    if value is None or isinstance(value, (dict, list)):
        return ["==", ["get", prop], value]
    as_text = value if isinstance(value, str) else (
        ('true' if value else 'false') if isinstance(value, bool) else
        (str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)))
    exprs = [["==", ["get", prop], value]]
    if as_text != value:
        exprs.append(["==", ["get", prop], as_text])
    if as_text != '':
        # to-string(null) es "": con el texto vacío no se usa, para que no coincida con los nulos
        exprs.append(["==", ["to-string", ["get", prop]], as_text])
    if not isinstance(value, bool):
        try:
            number = float(value)
            if math.isfinite(number) and number != value:
                exprs.append(["==", ["get", prop], int(number) if number.is_integer() else number])
        except (TypeError, ValueError):
            pass
    return ["any"] + exprs


def _between_upper_inclusive(f, between_tops):
    if not between_tops:
        return True
    try:
        from gvsigol_symbology.sld_builder import between_upper_inclusive
    except ImportError:  # gvsigol anterior: [mín, máx] como antes
        return True
    return between_upper_inclusive(f, between_tops)


def style_between_tops(rules):
    '''Máximos de los intervalos del estilo (vacío con un gvsigol anterior).'''
    try:
        from gvsigol_symbology.sld_builder import between_tops
    except ImportError:
        return {}
    return between_tops(rules)


def convert_filter_to_mapbox(filter_json_str, between_tops=None):
    """
    Convierte un filtro JSON de gvSIG Online a formato de filtro Mapbox GL.
    
    Formatos de entrada soportados (gvSIG Online):
    
    1. Formato UniqueValues/Intervals (el más común):
       {"operation": "is_equal_to", "field": "campo", "value": "valor"}
    
    2. Formato alternativo:
       {"type": "is_equal_to", "property_name": "campo", "value1": "valor"}
    
    3. Array de filtros:
       [{"operation": "is_equal_to", "field": "campo", "value": "valor"}]
    
    Formato de salida (Mapbox GL):
    ["==", ["get", "campo"], "valor"]

    between_tops: máximo de los intervalos por campo (sld_builder.between_tops de todas las reglas
    del estilo). Con él, cada intervalo es [mín, máx) salvo el último, como en el SLD de GeoServer;
    sin él, [mín, máx] (comportamiento anterior).
    """
    if not filter_json_str or filter_json_str.strip() == '':
        return None
    
    try:
        filter_data = json.loads(filter_json_str)
        
        # Si es un objeto único, convertirlo a lista
        if isinstance(filter_data, dict):
            filters = [filter_data]
        elif isinstance(filter_data, list):
            filters = filter_data
        else:
            return None
        
        if not filters or len(filters) == 0:
            return None
        
        mapbox_filters = []
        
        for f in filters:
            # Soportar múltiples formatos de nombres de campos
            # Formato 1: operation/field/value (UniqueValues, Intervals)
            # Formato 2: type/property_name/value1 (SLD import)
            filter_type = f.get('operation', f.get('type', ''))
            prop = f.get('field', f.get('property_name', f.get('property', '')))
            value = f.get('value', f.get('value1', ''))
            
            if not filter_type or not prop:
                logger.warning(f"Filter missing operation or field: {f}")
                continue
            
            # Normalizar el tipo de filtro (quitar guiones bajos y convertir a minúsculas)
            filter_type_lower = filter_type.lower().replace('_', '').replace(' ', '')
            
            if filter_type_lower in ['isequalto', 'propertyisequalto', 'equalto']:
                mapbox_filters.append(equality_filter(prop, value))
            elif filter_type_lower in ['isnotequalto', 'propertyisnotequalto', 'notequalto', 'isnotequal']:
                mapbox_filters.append(["!", equality_filter(prop, value)])
            elif filter_type_lower in ['islessthan', 'propertyislessthan', 'lessthan']:
                try:
                    mapbox_filters.append(["<", ["get", prop], float(value)])
                except:
                    mapbox_filters.append(["<", ["get", prop], value])
            elif filter_type_lower in ['islessthanorequalto', 'propertyislessthanorequalto', 'lessthanorequalto']:
                try:
                    mapbox_filters.append(["<=", ["get", prop], float(value)])
                except:
                    mapbox_filters.append(["<=", ["get", prop], value])
            elif filter_type_lower in ['isgreaterthan', 'propertyisgreaterthan', 'greaterthan']:
                try:
                    mapbox_filters.append([">", ["get", prop], float(value)])
                except:
                    mapbox_filters.append([">", ["get", prop], value])
            elif filter_type_lower in ['isgreaterthanorequalto', 'propertyisgreaterthanorequalto', 'greaterthanorequalto']:
                try:
                    mapbox_filters.append([">=", ["get", prop], float(value)])
                except:
                    mapbox_filters.append([">=", ["get", prop], value])
            elif filter_type_lower in ['islike', 'propertyislike', 'like']:
                # Mapbox no soporta LIKE directamente
                clean_value = str(value).replace('%', '')
                mapbox_filters.append(["in", clean_value, ["get", prop]])
            elif filter_type_lower in ['isnull', 'propertyisnull', 'null']:
                mapbox_filters.append(["==", ["get", prop], None])
            elif filter_type_lower in ['isnotnull', 'propertyisnotnull', 'notnull']:
                mapbox_filters.append(["!=", ["get", prop], None])
            elif filter_type_lower in ['isbetween', 'propertyisbetween', 'between']:
                lower = f.get('value', f.get('value1', f.get('lowerBoundary', '')))
                upper = f.get('value2', f.get('upperBoundary', ''))
                upper_op = "<=" if _between_upper_inclusive(f, between_tops) else "<"
                try:
                    mapbox_filters.append(["all", 
                        [">=", ["get", prop], float(lower)],
                        [upper_op, ["get", prop], float(upper)]
                    ])
                except:
                    mapbox_filters.append(["all", 
                        [">=", ["get", prop], lower],
                        [upper_op, ["get", prop], upper]
                    ])
            else:
                logger.warning(f"Unknown filter type: {filter_type} in filter: {f}")
        
        if len(mapbox_filters) == 0:
            return None
        elif len(mapbox_filters) == 1:
            return mapbox_filters[0]
        else:
            return ["all"] + mapbox_filters
            
    except Exception as e:
        logger.warning(f"Error parsing filter '{filter_json_str}': {e}")
        return None


def is_else_filter(filter_json_str):
    """True si la regla es la clase «resto de valores»."""
    if not filter_json_str or not str(filter_json_str).strip():
        return False
    try:
        data = json.loads(filter_json_str) if isinstance(filter_json_str, str) else filter_json_str
    except (TypeError, ValueError):
        return False
    if isinstance(data, list):
        return len(data) == 1 and is_else_filter(data[0])
    if isinstance(data, dict):
        return data.get('operation') == 'else' or data.get('type') == 'else'
    return False


def mapbox_else_filter(rules):
    """
    Filtro Mapbox de la clase resto: lo que no cumple ninguna otra regla de simbología.
    Las reglas de etiqueta (_text) no cuentan: no deciden el símbolo.
    """
    parts = []
    for rule in rules:
        if (rule.name or '').endswith('_text') or is_else_filter(rule.filter):
            continue
        if not (rule.filter or '').strip():
            return ["==", ["literal", 1], 0]
        converted = convert_filter_to_mapbox(rule.filter, style_between_tops(rules))
        if converted:
            parts.append(converted)
    if not parts:
        return None
    if len(parts) == 1:
        return ["!", parts[0]]
    return ["!", ["any"] + parts]


# ---------------------------------------------------------------------------
# Marcas que no son círculo (cuadrado, triángulo, estrella, cruz)
# ---------------------------------------------------------------------------
# Mapbox solo tiene círculos. El resto de formas se pintan como icono: el conversor genera
# un SVG con la forma (data: URI) y lo publica en "icons" con su tamaño, como las imágenes
# externas; el visor ya los carga y los escala a ese tamaño (mapboxExternalIcons.js).
# Los círculos siguen como capa "circle", exactamente como antes.

_SVG_COLOR_RE = re.compile(r'^(#[0-9A-Fa-f]{3}|#[0-9A-Fa-f]{6}|[A-Za-z]{3,20})$')


def _svg_color(value):
    value = (value or '').strip()
    return value if _SVG_COLOR_RE.match(value) and value.lower() != 'none' else None


def _svg_number(value, default):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    return n if n == n else default  # NaN -> default


def _mark_shape_points(name, size):
    """Vértices de la forma centrada en (0, 0) para una marca de `size` px (como GeoTools)."""
    r = size / 2.0
    if name == 'square':
        return [(-r, -r), (r, -r), (r, r), (-r, r)]
    if name == 'triangle':
        # equilátero inscrito en la circunferencia, con un vértice arriba
        return [(r * math.cos(math.radians(a)), r * math.sin(math.radians(a))) for a in (-90, 30, 150)]
    if name == 'star':
        pts = []
        for i in range(10):
            radius = r if i % 2 == 0 else r * 0.382
            a = math.radians(-90 + i * 36)
            pts.append((radius * math.cos(a), radius * math.sin(a)))
        return pts
    if name in ('cross', 'x'):
        t = size * 0.125  # media anchura del brazo (cruz de GeoTools: brazo de 1/4 del tamaño)
        pts = [(-t, -r), (t, -r), (t, -t), (r, -t), (r, t), (t, t), (t, r), (-t, r), (-t, t), (-r, t),
               (-r, -t), (-t, -t)]
        if name == 'x':
            c, s = math.cos(math.radians(45)), math.sin(math.radians(45))
            pts = [(x * c - y * s, x * s + y * c) for x, y in pts]
        return pts
    return None


def mark_icon_spec(symbolizer):
    """
    (nombre, {"url": data URI SVG, "size": px}) para una marca que no es círculo, o None.
    El nombre depende solo del aspecto, así que marcas iguales comparten icono.
    """
    name = (getattr(symbolizer, 'well_known_name', None) or 'circle').strip().lower()
    if name == 'circle':
        return None
    size = max(1.0, _svg_number(getattr(symbolizer, 'size', None), 8))
    points = _mark_shape_points(name, size)
    if not points:
        return None
    fill = _svg_color(getattr(symbolizer, 'fill', None))
    stroke = _svg_color(getattr(symbolizer, 'stroke', None))
    stroke_width = max(0.0, _svg_number(getattr(symbolizer, 'stroke_width', None), 0))
    if not stroke:
        stroke_width = 0.0
    fill_opacity = min(1.0, max(0.0, _svg_number(getattr(symbolizer, 'fill_opacity', None), 1.0)))
    stroke_opacity = min(1.0, max(0.0, _svg_number(getattr(symbolizer, 'stroke_opacity', None), 1.0)))
    dash = parse_dash_array(getattr(symbolizer, 'stroke_dash_array', None))

    # El borde sobresale media anchura por cada lado: el lienzo lo incluye
    canvas = int(math.ceil(size + stroke_width))
    c = canvas / 2.0
    d = ' '.join('%s%s,%s' % ('M' if i == 0 else 'L', round(c + x, 3), round(c + y, 3))
                 for i, (x, y) in enumerate(points)) + ' Z'
    attrs = ['d="%s"' % d,
             'fill="%s"' % (fill or 'none')]
    if fill:
        attrs.append('fill-opacity="%s"' % round(fill_opacity, 3))
    if stroke and stroke_width > 0:
        attrs += ['stroke="%s"' % stroke, 'stroke-width="%s"' % round(stroke_width, 3),
                  'stroke-opacity="%s"' % round(stroke_opacity, 3), 'stroke-linejoin="round"']
        if dash:
            attrs.append('stroke-dasharray="%s"' % ' '.join(str(round(v, 3)) for v in dash))
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">'
           '<path %s/></svg>') % (canvas, canvas, canvas, canvas, ' '.join(attrs))

    import base64
    import hashlib
    url = 'data:image/svg+xml;base64,' + base64.b64encode(svg.encode('utf-8')).decode('ascii')
    icon_name = 'gvsigol-mark-' + hashlib.sha1(svg.encode('utf-8')).hexdigest()[:12]
    return icon_name, {"url": url, "size": canvas}


def convert_mark_symbolizer(symbolizer, layer_id, rule_name, source_layer):
    """Convierte MarkSymbolizer a capa Mapbox GL: "circle" para círculos, "symbol" con icono SVG para el resto."""
    icon = mark_icon_spec(symbolizer)
    if icon is not None:
        layout = {
            "icon-image": icon[0],
            "icon-size": 1,
            # Como los círculos: nunca se ocultan por colisión con otros símbolos
            "icon-allow-overlap": True,
            "icon-ignore-placement": True,
        }
        rotation = _svg_number(getattr(symbolizer, 'rotation', None), 0)
        if rotation:
            layout["icon-rotate"] = rotation
        return {
            "id": f"{layer_id}_{rule_name}_point",
            "type": "symbol",
            "source": "gvsigol",
            "source-layer": source_layer,
            "layout": layout,
            "paint": {}
        }
    layer = {
        "id": f"{layer_id}_{rule_name}_point",
        "type": "circle",
        "source": "gvsigol",
        "source-layer": source_layer,
        "paint": {}
    }
    
    # Circle radius (size / 2)
    if symbolizer.size:
        layer["paint"]["circle-radius"] = symbolizer.size / 2
    
    # Fill color
    if symbolizer.fill:
        fill_color = hex_to_rgba(symbolizer.fill, symbolizer.fill_opacity or 1.0)
        if fill_color:
            layer["paint"]["circle-color"] = fill_color
            # Aplicar opacidad por separado
            if symbolizer.fill_opacity is not None and symbolizer.fill_opacity < 1.0:
                layer["paint"]["circle-opacity"] = symbolizer.fill_opacity
    
    # Fill opacity
    if symbolizer.fill_opacity is not None and symbolizer.fill_opacity < 1.0:
        layer["paint"]["circle-opacity"] = symbolizer.fill_opacity
    
    # Stroke color
    if symbolizer.stroke:
        stroke_color = hex_to_rgba(symbolizer.stroke, symbolizer.stroke_opacity or 1.0)
        if stroke_color:
            layer["paint"]["circle-stroke-color"] = stroke_color
            # Aplicar opacidad por separado
            if symbolizer.stroke_opacity is not None and symbolizer.stroke_opacity < 1.0:
                layer["paint"]["circle-stroke-opacity"] = symbolizer.stroke_opacity
    
    # Stroke width
    if symbolizer.stroke_width:
        layer["paint"]["circle-stroke-width"] = symbolizer.stroke_width
    
    # Stroke opacity
    if symbolizer.stroke_opacity is not None and symbolizer.stroke_opacity < 1.0:
        layer["paint"]["circle-stroke-opacity"] = symbolizer.stroke_opacity
    
    return layer


def convert_line_symbolizer(symbolizer, layer_id, rule_name, source_layer):
    """Convierte LineSymbolizer a capa Mapbox GL (line)."""
    layer = {
        "id": f"{layer_id}_{rule_name}_line",
        "type": "line",
        "source": "gvsigol",
        "source-layer": source_layer,
        "paint": {},
        "layout": {
            "line-join": "round",
            "line-cap": "round"
        }
    }
    
    # Stroke color
    if symbolizer.stroke:
        stroke_color = hex_to_rgba(symbolizer.stroke, symbolizer.stroke_opacity or 1.0)
        if stroke_color:
            layer["paint"]["line-color"] = stroke_color
            # Aplicar opacidad por separado
            if symbolizer.stroke_opacity is not None and symbolizer.stroke_opacity < 1.0:
                layer["paint"]["line-opacity"] = symbolizer.stroke_opacity
    
    # Stroke width
    if symbolizer.stroke_width:
        layer["paint"]["line-width"] = symbolizer.stroke_width
    
    # Stroke opacity
    if symbolizer.stroke_opacity is not None and symbolizer.stroke_opacity < 1.0:
        layer["paint"]["line-opacity"] = symbolizer.stroke_opacity
    
    # Dash array: Mapbox lo mide en múltiplos del grosor (SLD, en px)
    dash = dash_in_width_units(symbolizer.stroke_dash_array, symbolizer.stroke_width)
    if dash:
        layer["paint"]["line-dasharray"] = dash
    
    return layer


def convert_polygon_symbolizer(symbolizer, layer_id, rule_name, source_layer):
    """Convierte PolygonSymbolizer a capas Mapbox GL (fill + line para borde)."""
    layers = []
    
    # Capa de relleno
    fill_layer = {
        "id": f"{layer_id}_{rule_name}_fill",
        "type": "fill",
        "source": "gvsigol",
        "source-layer": source_layer,
        "paint": {}
    }
    
    # Fill color
    if symbolizer.fill:
        fill_color = hex_to_rgba(symbolizer.fill, symbolizer.fill_opacity or 1.0)
        if fill_color:
            fill_layer["paint"]["fill-color"] = fill_color
            # Aplicar opacidad por separado
            if symbolizer.fill_opacity is not None and symbolizer.fill_opacity < 1.0:
                fill_layer["paint"]["fill-opacity"] = symbolizer.fill_opacity
    
    # Fill opacity
    if symbolizer.fill_opacity is not None and symbolizer.fill_opacity < 1.0:
        fill_layer["paint"]["fill-opacity"] = symbolizer.fill_opacity
    
    layers.append(fill_layer)
    
    # Capa de borde (si hay stroke)
    if symbolizer.stroke and symbolizer.stroke_width and symbolizer.stroke_width > 0:
        stroke_layer = {
            "id": f"{layer_id}_{rule_name}_stroke",
            "type": "line",
            "source": "gvsigol",
            "source-layer": source_layer,
            "paint": {},
            "layout": {
                "line-join": "round",
                "line-cap": "round"
            }
        }
        
        stroke_color = hex_to_rgba(symbolizer.stroke, symbolizer.stroke_opacity or 1.0)
        if stroke_color:
            stroke_layer["paint"]["line-color"] = stroke_color
            # Aplicar opacidad por separado
            if symbolizer.stroke_opacity is not None and symbolizer.stroke_opacity < 1.0:
                stroke_layer["paint"]["line-opacity"] = symbolizer.stroke_opacity
        
        stroke_layer["paint"]["line-width"] = symbolizer.stroke_width
        
        if symbolizer.stroke_opacity is not None and symbolizer.stroke_opacity < 1.0:
            stroke_layer["paint"]["line-opacity"] = symbolizer.stroke_opacity
        
        dash = dash_in_width_units(symbolizer.stroke_dash_array, symbolizer.stroke_width)
        if dash:
            stroke_layer["paint"]["line-dasharray"] = dash
        
        layers.append(stroke_layer)
    
    return layers


# ---------------------------------------------------------------------------
# Fuentes de las etiquetas en el navegador
# ---------------------------------------------------------------------------
# Las fuentes del editor son las del servidor de GeoServer (Linux: DejaVu, Liberation...).
# Si el navegador no la tiene, usa la siguiente de la lista: se pone la equivalente más
# parecida que suele haber en Windows/Mac y después el tipo genérico, en vez de Open Sans/Arial
# para todo. El grosor y la cursiva se repiten en cada fuente porque mapbox-to-css-font (SPA)
# toma el de la ÚLTIMA de la lista: con "... Regular" al final la negrita se perdía.
FONT_EQUIVALENTS = {
    'dejavu sans': 'Verdana',
    'bitstream vera sans': 'Verdana',
    'dejavu serif': 'Georgia',
    'bitstream vera serif': 'Georgia',
    'dejavu sans mono': 'Consolas',
    'bitstream vera sans mono': 'Consolas',
    'liberation sans': 'Arial',
    'liberation serif': 'Times New Roman',
    'liberation mono': 'Courier New',
}


def _generic_font_family(family):
    name = family.lower()
    if 'mono' in name or name in ('dialoginput', 'courier', 'courier new', 'consolas'):
        return 'monospace'
    if ('serif' in name and 'sans' not in name) or name in ('times', 'times new roman', 'georgia'):
        return 'serif'
    return 'sans-serif'


def font_stack(family, suffix):
    """
    text-font de Mapbox: la fuente elegida, su equivalente habitual en el navegador y el
    genérico, todas con el mismo sufijo de grosor/estilo ("Regular", "Bold", "Bold Italic"...).
    """
    family = (family or 'Arial').strip() or 'Arial'
    suffix = (suffix or 'Regular').strip() or 'Regular'
    stack = [family]
    equivalent = FONT_EQUIVALENTS.get(family.lower())
    if equivalent and equivalent.lower() != family.lower():
        stack.append(equivalent)
    stack.append(_generic_font_family(family))
    return [f"{f} {suffix}" for f in stack]


def convert_text_symbolizer(symbolizer, layer_id, rule_name, source_layer):
    """Convierte TextSymbolizer a capa Mapbox GL (symbol)."""
    # NOTA: Si existe TextSymbolizer en BD, se dibuja. No validar is_actived (bug legacy).
    
    layer = {
        "id": f"{layer_id}_{rule_name}_label",
        "type": "symbol",
        "source": "gvsigol",
        "source-layer": source_layer,
        "layout": {},
        "paint": {}
    }
    
    # Label field - CRÍTICO: sin esto las etiquetas no se renderizan
    if symbolizer.label:
        layer["layout"]["text-field"] = ["get", symbolizer.label]
        logger.info(f"TextSymbolizer id={symbolizer.id}: using label field '{symbolizer.label}'")
    else:
        # Si no hay label definido, no generar la capa
        logger.warning(f"TextSymbolizer id={symbolizer.id} without label field for layer {layer_id}, rule {rule_name} - SKIPPING")
        return None
    
    # Font - Normalizar y añadir fallbacks para compatibilidad con OpenLayers
    font_family = symbolizer.font_family or "Arial"
    font_weight = symbolizer.font_weight or "Regular"
    
    # Normalizar font_weight (puede venir en minúsculas desde BD)
    font_weight_map = {
        'normal': 'Regular',
        'bold': 'Bold',
        'italic': 'Italic',
        'bold italic': 'Bold Italic',
        'bolditalic': 'Bold Italic'
    }
    normalized_weight = font_weight_map.get(font_weight.lower(), font_weight) if isinstance(font_weight, str) else 'Regular'
    
    # Usar array de fuentes con fallbacks para OpenLayers/ol-mapbox-style
    layer["layout"]["text-font"] = font_stack(font_family, normalized_weight)
    
    # Font size
    if symbolizer.font_size:
        layer["layout"]["text-size"] = symbolizer.font_size
    else:
        layer["layout"]["text-size"] = 12  # Tamaño por defecto
    
    # Propiedades de layout obligatorias para evitar problemas de renderizado
    layer["layout"]["text-allow-overlap"] = False
    layer["layout"]["text-ignore-placement"] = False
    layer["layout"]["text-optional"] = True  # Permite ocultar etiqueta si hay colisiones
    
    # Anchor/offset
    if symbolizer.anchor_point_x is not None and symbolizer.anchor_point_y is not None:
        layer["layout"]["text-offset"] = [symbolizer.anchor_point_x, symbolizer.anchor_point_y]
    else:
        # Anchor por defecto
        layer["layout"]["text-anchor"] = "center"
    
    # Text color
    if symbolizer.fill:
        text_color = hex_to_rgba(symbolizer.fill, symbolizer.fill_opacity or 1.0)
        if text_color:
            layer["paint"]["text-color"] = text_color
            # Aplicar opacidad por separado
            if symbolizer.fill_opacity is not None and symbolizer.fill_opacity < 1.0:
                layer["paint"]["text-opacity"] = symbolizer.fill_opacity
    else:
        # Color por defecto
        layer["paint"]["text-color"] = "rgb(0, 0, 0)"
    
    # Halo (outline)
    halo_opacity = 1.0 if symbolizer.halo_fill_opacity is None else symbolizer.halo_fill_opacity
    if symbolizer.halo_fill and symbolizer.halo_radius and halo_opacity > 0:
        halo_color = hex_to_rgba(symbolizer.halo_fill)
        if halo_color:
            # Mapbox no tiene text-halo-opacity: la opacidad va en el alfa del color
            if halo_opacity < 1.0 and halo_color.startswith('rgb('):
                halo_color = halo_color.replace('rgb(', 'rgba(').replace(')', ', %s)' % round(halo_opacity, 3))
            layer["paint"]["text-halo-color"] = halo_color
            layer["paint"]["text-halo-width"] = symbolizer.halo_radius
    
    # Logging para debugging
    logger.debug(f"Generated text layer: id={layer['id']}, text-field={layer['layout'].get('text-field')}, text-font={layer['layout'].get('text-font')}")
    
    return layer


def external_graphic_icon_name(online_resource):
    """Derive Mapbox icon-image id from an ExternalGraphic onlineResource URL/path."""
    if not online_resource:
        return None
    name = online_resource.rstrip('/').split('/')[-1]
    if '.' in name:
        name = name.rsplit('.', 1)[0]
    return name or None


def resolve_external_graphic_url(online_resource):
    """Return a same-deployment path for a symbol-library graphic.

    Prefer relative MEDIA_URL paths (e.g. /media/symbol_libraries/lib/icon.png).
    Absolutizing with BASE_URL often yields a wrong host (e.g. https://localhost)
    that then fails CORS when the SPA runs on another origin. The frontend
    resolves relative paths against GVSIGOL_BASE / window.location.
    """
    if not online_resource:
        return None
    from gvsigol_symbology.utils import localize_media_asset_url
    url = localize_media_asset_url(online_resource.strip())
    if not url:
        return None
    if url.startswith('http://') or url.startswith('https://'):
        # External (non-local-media) absolute URL — leave as-is
        return url
    if not url.startswith('/'):
        media = getattr(settings, 'MEDIA_URL', '/media/') or '/media/'
        url = media.rstrip('/') + '/' + url.lstrip('/')
    return url


def collect_external_graphic_icons(layer):
    """
    Map icon-image names to media URL + SLD pixel size for ol-mapbox-style getImage().

    Mapbox ``icon-size`` is a factor of the *image* dimensions. Library PNGs are
    often much larger than the SLD Size (map pixels), so the viewer must scale
    the loaded image to ``size`` and keep icon-size ≈ 1.
    """
    icons = {}
    egs = ExternalGraphicSymbolizer.objects.filter(
        rule__style__stylelayer__layer=layer
    ).distinct()
    for eg in egs:
        icon_name = external_graphic_icon_name(eg.online_resource)
        icon_url = resolve_external_graphic_url(eg.online_resource)
        if icon_name and icon_url:
            try:
                target_size = int(eg.size) if eg.size else 32
            except (TypeError, ValueError):
                target_size = 32
            icons[icon_name] = {
                "url": icon_url,
                "size": max(1, target_size),
            }
    marks = MarkSymbolizer.objects.filter(
        rule__style__stylelayer__layer=layer
    ).exclude(well_known_name='circle').distinct()
    for mark in marks:
        spec = mark_icon_spec(mark)
        if spec:
            icons[spec[0]] = spec[1]
    # Simbolizadores nuevos (con opciones): marcas y decoraciones de líneas
    for model in (MarkSymbolizer, LineSymbolizer):
        for sym in model.objects.filter(rule__style__stylelayer__layer=layer, options__isnull=False).distinct():
            options = symbol_options.of(sym)
            if options is not None:
                icons.update(new_symbol_icons(sym, options))
    return icons


def convert_external_graphic_symbolizer(symbolizer, layer_id, rule_name, source_layer):
    """Convierte ExternalGraphicSymbolizer a capa Mapbox GL (symbol con icon)."""
    layer = {
        "id": f"{layer_id}_{rule_name}_icon",
        "type": "symbol",
        "source": "gvsigol",
        "source-layer": source_layer,
        "layout": {},
        "paint": {}
    }
    
    # Icon image name; URL + SLD size are in API response "icons" for getImage()
    if symbolizer.online_resource:
        icon_name = external_graphic_icon_name(symbolizer.online_resource)
        if icon_name:
            layer["layout"]["icon-image"] = icon_name
    
    # Display size is applied by pre-scaling the PNG to SLD Size in the viewer.
    # icon-size is a multiplier of the image pixels; keep 1 to avoid huge icons.
    layer["layout"]["icon-size"] = 1
    # Como los círculos: el icono nunca se oculta por colisión (el visor activa declutter en
    # las capas de teselas vectoriales para que no se pisen las etiquetas)
    layer["layout"]["icon-allow-overlap"] = True
    layer["layout"]["icon-ignore-placement"] = True
    
    # Rotation
    if symbolizer.rotation:
        layer["layout"]["icon-rotate"] = symbolizer.rotation
    
    # Opacity
    if symbolizer.opacity is not None and symbolizer.opacity < 1:
        layer["paint"]["icon-opacity"] = symbolizer.opacity
    
    return layer


def parse_ogc_filter_from_sld(filter_elem, namespaces):
    """
    Parsea un filtro OGC desde SLD XML y lo convierte a formato Mapbox GL.
    
    Soporta:
    - PropertyIsEqualTo
    - PropertyIsNotEqualTo
    - PropertyIsLessThan
    - PropertyIsLessThanOrEqualTo
    - PropertyIsGreaterThan
    - PropertyIsGreaterThanOrEqualTo
    - PropertyIsLike
    - PropertyIsNull
    - PropertyIsBetween
    - And, Or, Not (operadores lógicos)
    
    Args:
        filter_elem: Elemento XML del filtro (<ogc:Filter>)
        namespaces: Diccionario de namespaces XML
    
    Returns:
        list o None: Filtro en formato Mapbox GL o None si no se puede parsear
    """
    if filter_elem is None:
        return None
    
    try:
        # PropertyIsEqualTo
        prop_is_equal = filter_elem.find('ogc:PropertyIsEqualTo', namespaces)
        if prop_is_equal is not None:
            prop_name = prop_is_equal.find('ogc:PropertyName', namespaces)
            literal = prop_is_equal.find('ogc:Literal', namespaces)
            if prop_name is not None and literal is not None:
                value = literal.text
                # Intentar convertir a número si es posible
                try:
                    value = float(value) if '.' in value else int(value)
                except:
                    pass
                return ["==", ["get", prop_name.text], value]
        
        # PropertyIsNotEqualTo
        prop_is_not_equal = filter_elem.find('ogc:PropertyIsNotEqualTo', namespaces)
        if prop_is_not_equal is not None:
            prop_name = prop_is_not_equal.find('ogc:PropertyName', namespaces)
            literal = prop_is_not_equal.find('ogc:Literal', namespaces)
            if prop_name is not None and literal is not None:
                value = literal.text
                try:
                    value = float(value) if '.' in value else int(value)
                except:
                    pass
                return ["!=", ["get", prop_name.text], value]
        
        # PropertyIsLessThan
        prop_is_less = filter_elem.find('ogc:PropertyIsLessThan', namespaces)
        if prop_is_less is not None:
            prop_name = prop_is_less.find('ogc:PropertyName', namespaces)
            literal = prop_is_less.find('ogc:Literal', namespaces)
            if prop_name is not None and literal is not None:
                try:
                    value = float(literal.text)
                except:
                    value = literal.text
                return ["<", ["get", prop_name.text], value]
        
        # PropertyIsLessThanOrEqualTo
        prop_is_less_or_equal = filter_elem.find('ogc:PropertyIsLessThanOrEqualTo', namespaces)
        if prop_is_less_or_equal is not None:
            prop_name = prop_is_less_or_equal.find('ogc:PropertyName', namespaces)
            literal = prop_is_less_or_equal.find('ogc:Literal', namespaces)
            if prop_name is not None and literal is not None:
                try:
                    value = float(literal.text)
                except:
                    value = literal.text
                return ["<=", ["get", prop_name.text], value]
        
        # PropertyIsGreaterThan
        prop_is_greater = filter_elem.find('ogc:PropertyIsGreaterThan', namespaces)
        if prop_is_greater is not None:
            prop_name = prop_is_greater.find('ogc:PropertyName', namespaces)
            literal = prop_is_greater.find('ogc:Literal', namespaces)
            if prop_name is not None and literal is not None:
                try:
                    value = float(literal.text)
                except:
                    value = literal.text
                return [">", ["get", prop_name.text], value]
        
        # PropertyIsGreaterThanOrEqualTo
        prop_is_greater_or_equal = filter_elem.find('ogc:PropertyIsGreaterThanOrEqualTo', namespaces)
        if prop_is_greater_or_equal is not None:
            prop_name = prop_is_greater_or_equal.find('ogc:PropertyName', namespaces)
            literal = prop_is_greater_or_equal.find('ogc:Literal', namespaces)
            if prop_name is not None and literal is not None:
                try:
                    value = float(literal.text)
                except:
                    value = literal.text
                return [">=", ["get", prop_name.text], value]
        
        # PropertyIsLike
        prop_is_like = filter_elem.find('ogc:PropertyIsLike', namespaces)
        if prop_is_like is not None:
            prop_name = prop_is_like.find('ogc:PropertyName', namespaces)
            literal = prop_is_like.find('ogc:Literal', namespaces)
            if prop_name is not None and literal is not None:
                # Mapbox no soporta LIKE directamente, usar "in" (sin comodines ni el escape «!»
                # que pone el SLD de «Contiene»: %a!.b% -> a.b)
                clean_value = re.sub(r'!(.)', r'\1', (literal.text or '').replace('%', '').replace('*', ''))
                return ["in", clean_value, ["get", prop_name.text]]
        
        # PropertyIsNull
        prop_is_null = filter_elem.find('ogc:PropertyIsNull', namespaces)
        if prop_is_null is not None:
            prop_name = prop_is_null.find('ogc:PropertyName', namespaces)
            if prop_name is not None:
                return ["==", ["get", prop_name.text], None]
        
        # PropertyIsBetween
        prop_is_between = filter_elem.find('ogc:PropertyIsBetween', namespaces)
        if prop_is_between is not None:
            prop_name = prop_is_between.find('ogc:PropertyName', namespaces)
            lower_boundary = prop_is_between.find('ogc:LowerBoundary/ogc:Literal', namespaces)
            upper_boundary = prop_is_between.find('ogc:UpperBoundary/ogc:Literal', namespaces)
            if prop_name is not None and lower_boundary is not None and upper_boundary is not None:
                try:
                    lower = float(lower_boundary.text)
                    upper = float(upper_boundary.text)
                except:
                    lower = lower_boundary.text
                    upper = upper_boundary.text
                return ["all",
                    [">=", ["get", prop_name.text], lower],
                    ["<=", ["get", prop_name.text], upper]
                ]
        
        # And (operador lógico)
        and_filter = filter_elem.find('ogc:And', namespaces)
        if and_filter is not None:
            sub_filters = []
            for child in and_filter:
                # Crear un elemento temporal para parsear cada hijo
                temp_filter = ET.Element('Filter')
                temp_filter.append(child)
                sub_filter = parse_ogc_filter_from_sld(temp_filter, namespaces)
                if sub_filter:
                    sub_filters.append(sub_filter)
            if len(sub_filters) > 0:
                return ["all"] + sub_filters
        
        # Or (operador lógico)
        or_filter = filter_elem.find('ogc:Or', namespaces)
        if or_filter is not None:
            sub_filters = []
            for child in or_filter:
                temp_filter = ET.Element('Filter')
                temp_filter.append(child)
                sub_filter = parse_ogc_filter_from_sld(temp_filter, namespaces)
                if sub_filter:
                    sub_filters.append(sub_filter)
            if len(sub_filters) > 0:
                return ["any"] + sub_filters
        
        # Not (operador lógico)
        not_filter = filter_elem.find('ogc:Not', namespaces)
        if not_filter is not None:
            for child in not_filter:
                temp_filter = ET.Element('Filter')
                temp_filter.append(child)
                sub_filter = parse_ogc_filter_from_sld(temp_filter, namespaces)
                if sub_filter:
                    return ["!", sub_filter]
        
        return None
        
    except Exception as e:
        logger.warning(f"Error parsing OGC filter: {e}")
        return None


def parse_sld_to_mapbox(style, layer_id, source_layer):
    """
    Parsea un SLD personalizado (tipo CS) y convierte a Mapbox GL Style.
    Soporta estilos básicos: Point, Line, Polygon, Text symbolizers.
    
    Args:
        style: Objeto Style con campo sld con el XML
        layer_id: ID de la capa
        source_layer: Nombre del source-layer
    
    Returns:
        list: Lista de capas Mapbox GL
    """
    if not style.sld:
        logger.warning(f"Style {style.id} has no SLD content")
        return []
    
    try:
        root = ET.fromstring(style.sld)
        
        # Namespaces comunes en SLD
        namespaces = {
            'sld': 'http://www.opengis.net/sld',
            'ogc': 'http://www.opengis.net/ogc',
            'se': 'http://www.opengis.net/se'
        }
        
        layers = []
        
        # Buscar todas las reglas (Rules)
        rules = root.findall('.//sld:Rule', namespaces)
        
        for idx, rule in enumerate(rules):
            rule_name = rule.find('sld:Name', namespaces)
            rule_name_str = rule_name.text if rule_name is not None and rule_name.text else f"rule_{idx}"
            rule_name_str = rule_name_str.replace(' ', '_').replace(':', '_')
            
            # Buscar filtros OGC
            filter_elem = rule.find('ogc:Filter', namespaces)
            mapbox_filter = parse_ogc_filter_from_sld(filter_elem, namespaces) if filter_elem is not None else None
            
            # Buscar escalas
            minscale_elem = rule.find('sld:MinScaleDenominator', namespaces)
            maxscale_elem = rule.find('sld:MaxScaleDenominator', namespaces)
            minscale = float(minscale_elem.text) if minscale_elem is not None and minscale_elem.text else None
            maxscale = float(maxscale_elem.text) if maxscale_elem is not None and maxscale_elem.text else None
            
            # Buscar PointSymbolizer
            point_symbolizers = rule.findall('.//sld:PointSymbolizer', namespaces)
            for ps in point_symbolizers:
                lyr = parse_point_symbolizer_from_sld(ps, namespaces, layer_id, rule_name_str, source_layer)
                if lyr:
                    if mapbox_filter:
                        lyr["filter"] = mapbox_filter
                    lyr = apply_scale_to_layer(lyr, minscale, maxscale)
                    layers.append(lyr)
            
            # Buscar LineSymbolizer
            line_symbolizers = rule.findall('.//sld:LineSymbolizer', namespaces)
            for ls in line_symbolizers:
                lyr = parse_line_symbolizer_from_sld(ls, namespaces, layer_id, rule_name_str, source_layer)
                if lyr:
                    if mapbox_filter:
                        lyr["filter"] = mapbox_filter
                    lyr = apply_scale_to_layer(lyr, minscale, maxscale)
                    layers.append(lyr)
            
            # Buscar PolygonSymbolizer
            polygon_symbolizers = rule.findall('.//sld:PolygonSymbolizer', namespaces)
            for pgs in polygon_symbolizers:
                lyrs = parse_polygon_symbolizer_from_sld(pgs, namespaces, layer_id, rule_name_str, source_layer)
                for lyr in lyrs:
                    if mapbox_filter:
                        lyr["filter"] = mapbox_filter
                    lyr = apply_scale_to_layer(lyr, minscale, maxscale)
                    layers.append(lyr)
            
            # Buscar TextSymbolizer
            text_symbolizers = rule.findall('.//sld:TextSymbolizer', namespaces)
            for ts in text_symbolizers:
                lyr = parse_text_symbolizer_from_sld(ts, namespaces, layer_id, rule_name_str, source_layer)
                if lyr:
                    # Validar capa de texto antes de añadir
                    is_valid, warnings = validate_text_layer(lyr)
                    for warning in warnings:
                        logger.warning(warning)
                    
                    if is_valid:
                        if mapbox_filter:
                            lyr["filter"] = mapbox_filter
                        lyr = apply_scale_to_layer(lyr, minscale, maxscale)
                        layers.append(lyr)
                    else:
                        logger.error(f"Skipping invalid text layer from SLD: {lyr.get('id')}")
        
        return layers
        
    except ET.ParseError as e:
        logger.error(f"Error parsing SLD XML for style {style.id}: {e}")
        return []
    except Exception as e:
        logger.error(f"Error parsing SLD for style {style.id}: {e}")
        return []


def parse_point_symbolizer_from_sld(symbolizer, namespaces, layer_id, rule_name, source_layer):
    """Parsea PointSymbolizer desde SLD XML."""
    layer = {
        "id": f"{layer_id}_{rule_name}_point",
        "type": "circle",
        "source": "gvsigol",
        "source-layer": source_layer,
        "paint": {}
    }
    
    # Buscar Graphic/Mark
    mark = symbolizer.find('.//sld:Mark', namespaces)
    if mark is not None:
        # Fill
        fill = mark.find('.//sld:Fill/sld:CssParameter[@name="fill"]', namespaces)
        if fill is not None and fill.text:
            layer["paint"]["circle-color"] = fill.text
        
        fill_opacity = mark.find('.//sld:Fill/sld:CssParameter[@name="fill-opacity"]', namespaces)
        if fill_opacity is not None and fill_opacity.text:
            try:
                layer["paint"]["circle-opacity"] = float(fill_opacity.text)
            except:
                pass
        
        # Stroke
        stroke = mark.find('.//sld:Stroke/sld:CssParameter[@name="stroke"]', namespaces)
        if stroke is not None and stroke.text:
            layer["paint"]["circle-stroke-color"] = stroke.text
        
        stroke_width = mark.find('.//sld:Stroke/sld:CssParameter[@name="stroke-width"]', namespaces)
        if stroke_width is not None and stroke_width.text:
            try:
                layer["paint"]["circle-stroke-width"] = float(stroke_width.text)
            except:
                pass
    
    # Size
    size = symbolizer.find('.//sld:Size', namespaces)
    if size is not None and size.text:
        try:
            layer["paint"]["circle-radius"] = float(size.text) / 2
        except:
            layer["paint"]["circle-radius"] = 4
    else:
        layer["paint"]["circle-radius"] = 4
    
    return layer


def parse_line_symbolizer_from_sld(symbolizer, namespaces, layer_id, rule_name, source_layer):
    """Parsea LineSymbolizer desde SLD XML."""
    layer = {
        "id": f"{layer_id}_{rule_name}_line",
        "type": "line",
        "source": "gvsigol",
        "source-layer": source_layer,
        "paint": {},
        "layout": {
            "line-join": "round",
            "line-cap": "round"
        }
    }
    
    # Stroke color
    stroke = symbolizer.find('.//sld:Stroke/sld:CssParameter[@name="stroke"]', namespaces)
    if stroke is not None and stroke.text:
        layer["paint"]["line-color"] = stroke.text
    
    # Stroke width
    stroke_width = symbolizer.find('.//sld:Stroke/sld:CssParameter[@name="stroke-width"]', namespaces)
    if stroke_width is not None and stroke_width.text:
        try:
            layer["paint"]["line-width"] = float(stroke_width.text)
        except:
            pass
    
    # Stroke opacity
    stroke_opacity = symbolizer.find('.//sld:Stroke/sld:CssParameter[@name="stroke-opacity"]', namespaces)
    if stroke_opacity is not None and stroke_opacity.text:
        try:
            layer["paint"]["line-opacity"] = float(stroke_opacity.text)
        except:
            pass
    
    # Stroke dasharray (en múltiplos del grosor, como Mapbox)
    stroke_dasharray = symbolizer.find('.//sld:Stroke/sld:CssParameter[@name="stroke-dasharray"]', namespaces)
    if stroke_dasharray is not None and stroke_dasharray.text:
        dash = dash_in_width_units(stroke_dasharray.text, layer["paint"].get("line-width"))
        if dash:
            layer["paint"]["line-dasharray"] = dash
    
    return layer


def parse_polygon_symbolizer_from_sld(symbolizer, namespaces, layer_id, rule_name, source_layer):
    """Parsea PolygonSymbolizer desde SLD XML."""
    layers = []
    
    # Capa de relleno
    fill_layer = {
        "id": f"{layer_id}_{rule_name}_fill",
        "type": "fill",
        "source": "gvsigol",
        "source-layer": source_layer,
        "paint": {}
    }
    
    # Fill color
    fill = symbolizer.find('.//sld:Fill/sld:CssParameter[@name="fill"]', namespaces)
    if fill is not None and fill.text:
        fill_layer["paint"]["fill-color"] = fill.text
    
    # Fill opacity
    fill_opacity = symbolizer.find('.//sld:Fill/sld:CssParameter[@name="fill-opacity"]', namespaces)
    if fill_opacity is not None and fill_opacity.text:
        try:
            fill_layer["paint"]["fill-opacity"] = float(fill_opacity.text)
        except:
            pass
    
    layers.append(fill_layer)
    
    # Capa de borde (Stroke)
    stroke = symbolizer.find('.//sld:Stroke/sld:CssParameter[@name="stroke"]', namespaces)
    stroke_width = symbolizer.find('.//sld:Stroke/sld:CssParameter[@name="stroke-width"]', namespaces)
    
    if stroke is not None and stroke.text and stroke_width is not None and stroke_width.text:
        try:
            width = float(stroke_width.text)
            if width > 0:
                stroke_layer = {
                    "id": f"{layer_id}_{rule_name}_stroke",
                    "type": "line",
                    "source": "gvsigol",
                    "source-layer": source_layer,
                    "paint": {
                        "line-color": stroke.text,
                        "line-width": width
                    },
                    "layout": {
                        "line-join": "round",
                        "line-cap": "round"
                    }
                }
                
                # Stroke opacity
                stroke_opacity = symbolizer.find('.//sld:Stroke/sld:CssParameter[@name="stroke-opacity"]', namespaces)
                if stroke_opacity is not None and stroke_opacity.text:
                    try:
                        stroke_layer["paint"]["line-opacity"] = float(stroke_opacity.text)
                    except:
                        pass
                
                # Stroke dasharray
                stroke_dasharray = symbolizer.find('.//sld:Stroke/sld:CssParameter[@name="stroke-dasharray"]', namespaces)
                if stroke_dasharray is not None and stroke_dasharray.text:
                    dash = dash_in_width_units(stroke_dasharray.text, width)
                    if dash:
                        stroke_layer["paint"]["line-dasharray"] = dash
                
                layers.append(stroke_layer)
        except:
            pass
    
    return layers


def parse_text_symbolizer_from_sld(symbolizer, namespaces, layer_id, rule_name, source_layer):
    """Parsea TextSymbolizer desde SLD XML."""
    layer = {
        "id": f"{layer_id}_{rule_name}_label",
        "type": "symbol",
        "source": "gvsigol",
        "source-layer": source_layer,
        "layout": {},
        "paint": {}
    }
    
    # Label (PropertyName) - CRÍTICO: sin esto las etiquetas no se renderizan
    label = symbolizer.find('.//sld:Label/ogc:PropertyName', namespaces)
    if label is not None and label.text:
        layer["layout"]["text-field"] = ["get", label.text]
    else:
        # Si no hay PropertyName, podría ser un literal
        label_literal = symbolizer.find('.//sld:Label', namespaces)
        if label_literal is not None and label_literal.text:
            layer["layout"]["text-field"] = label_literal.text
        else:
            # Sin label, no generar la capa
            logger.warning(f"TextSymbolizer in SLD without label for layer {layer_id}, rule {rule_name}")
            return None
    
    # Font - Normalizar y añadir fallbacks
    font_family = symbolizer.find('.//sld:Font/sld:CssParameter[@name="font-family"]', namespaces)
    font_size = symbolizer.find('.//sld:Font/sld:CssParameter[@name="font-size"]', namespaces)
    font_weight = symbolizer.find('.//sld:Font/sld:CssParameter[@name="font-weight"]', namespaces)
    
    if font_family is not None and font_family.text:
        weight_text = font_weight.text if font_weight is not None and font_weight.text else "Regular"
        
        # Normalizar font_weight
        font_weight_map = {
            'normal': 'Regular',
            'bold': 'Bold',
            'italic': 'Italic',
            'bold italic': 'Bold Italic',
            'bolditalic': 'Bold Italic'
        }
        normalized_weight = font_weight_map.get(weight_text.lower(), weight_text) if isinstance(weight_text, str) else 'Regular'
        
        # Array con fallbacks para compatibilidad
        layer["layout"]["text-font"] = font_stack(font_family.text, normalized_weight)
    else:
        # Fuentes por defecto si no se especifica en SLD
        layer["layout"]["text-font"] = ["Open Sans Regular", "Arial Unicode MS Regular"]
    
    if font_size is not None and font_size.text:
        try:
            layer["layout"]["text-size"] = float(font_size.text)
        except:
            layer["layout"]["text-size"] = 12
    else:
        layer["layout"]["text-size"] = 12  # Tamaño por defecto
    
    # Propiedades de layout obligatorias para evitar problemas de renderizado
    layer["layout"]["text-allow-overlap"] = False
    layer["layout"]["text-ignore-placement"] = False
    layer["layout"]["text-optional"] = True
    layer["layout"]["text-anchor"] = "center"
    
    # Fill color
    fill = symbolizer.find('.//sld:Fill/sld:CssParameter[@name="fill"]', namespaces)
    if fill is not None and fill.text:
        layer["paint"]["text-color"] = fill.text
    else:
        layer["paint"]["text-color"] = "rgb(0, 0, 0)"  # Color por defecto
    
    # Halo
    halo_fill = symbolizer.find('.//sld:Halo/sld:Fill/sld:CssParameter[@name="fill"]', namespaces)
    halo_radius = symbolizer.find('.//sld:Halo/sld:Radius', namespaces)
    
    if halo_fill is not None and halo_fill.text and halo_radius is not None and halo_radius.text:
        layer["paint"]["text-halo-color"] = halo_fill.text
        try:
            layer["paint"]["text-halo-width"] = float(halo_radius.text)
        except:
            pass
    
    # Logging para debugging
    logger.debug(f"Generated text layer from SLD: id={layer['id']}, text-field={layer['layout'].get('text-field')}")
    
    return layer


def create_heatmap_from_sld(style, layer_id, source_layer):
    """
    Crea una capa heatmap de Mapbox GL desde el SLD almacenado en el estilo.
    Los estilos tipo "MC" guardan el SLD directamente sin crear Rule/RasterSymbolizer.
    
    Args:
        style: Objeto Style con type='MC' y campo sld con el XML
        layer_id: ID de la capa
        source_layer: Nombre del source-layer
    
    Returns:
        dict: Capa Mapbox GL de tipo heatmap
    """
    if not style.sld:
        logger.warning(f"Style {style.id} is type MC but has no SLD content")
        return None
    
    try:
        # Parsear el SLD XML
        root = ET.fromstring(style.sld)
        
        # Namespaces comunes en SLD
        namespaces = {
            'sld': 'http://www.opengis.net/sld',
            'ogc': 'http://www.opengis.net/ogc'
        }
        
        # Buscar RasterSymbolizer
        raster_symbolizer = root.find('.//sld:RasterSymbolizer', namespaces)
        if raster_symbolizer is None:
            logger.warning(f"Style {style.id} SLD does not contain RasterSymbolizer")
            return None
        
        # Obtener opacidad
        opacity_elem = raster_symbolizer.find('sld:Opacity', namespaces)
        opacity = 0.6  # default
        if opacity_elem is not None and opacity_elem.text:
            try:
                opacity = float(opacity_elem.text)
            except:
                pass
        
        # Buscar ColorMap
        color_map = raster_symbolizer.find('sld:ColorMap', namespaces)
        color_stops = []
        
        if color_map is not None:
            # Obtener todas las entradas del ColorMap
            entries = color_map.findall('sld:ColorMapEntry', namespaces)
            
            for entry in entries:
                color = entry.get('color', '')
                quantity = entry.get('quantity', '0')
                label = entry.get('label', '')
                entry_opacity = entry.get('opacity', '1.0')
                
                try:
                    quantity_float = float(quantity)
                    opacity_float = float(entry_opacity) if entry_opacity else 1.0
                    
                    # Si es nodata, usar transparencia
                    if label and 'nodata' in label.lower():
                        color_rgb = "rgb(0,0,0)"
                        opacity_float = 0.0
                    else:
                        # Convertir color hex a rgb
                        if color:
                            hex_color = color.lstrip('#')
                            if len(hex_color) == 6:
                                r, g, b = tuple(int(hex_color[i:i+2], 16) for i in (0, 2, 4))
                                color_rgb = f"rgb({r}, {g}, {b})"
                            else:
                                color_rgb = color
                        else:
                            color_rgb = "rgb(0,0,0)"
                            opacity_float = 0.0
                    
                    color_stops.append(quantity_float)
                    # EXCEPCIÓN: heatmap-color requiere rgba() porque no tiene propiedad de opacidad separada
                    # A diferencia de otras propiedades de color (fill-color, line-color, etc.) que usan
                    # rgb() + *-opacity, heatmap-color debe combinar color y opacidad en formato rgba()
                    if color_rgb.startswith('rgb('):
                        # Extraer r,g,b y convertir a rgba
                        match = re.match(r'rgb\((\d+),\s*(\d+),\s*(\d+)\)', color_rgb)
                        if match:
                            r, g, b = match.groups()
                            color_stops.append(f"rgba({r},{g},{b},{opacity_float})")
                        else:
                            color_stops.append(f"rgba(0,0,0,{opacity_float})")
                    else:
                        color_stops.append(color_rgb)
                except Exception as e:
                    logger.warning(f"Error parsing ColorMapEntry: {e}")
                    continue
        
        # Crear la capa heatmap
        layer = {
            "id": f"{layer_id}_{style.name}_heatmap",
            "type": "heatmap",
            "source": "gvsigol",
            "source-layer": source_layer,
            "paint": {
                "heatmap-opacity": opacity,
                "heatmap-radius": [
                    "interpolate",
                    ["linear"],
                    ["zoom"],
                    0, 20,
                    9, 100,
                    22, 200
                ],
                "heatmap-intensity": [
                    "interpolate",
                    ["linear"],
                    ["zoom"],
                    0, 1,
                    9, 3
                ],
                "heatmap-weight": 1.0
            }
        }
        
        # Añadir color stops si se encontraron
        if len(color_stops) > 0:
            # Ordenar por quantity para asegurar orden correcto
            # Los color_stops están en formato: [quantity1, color1, quantity2, color2, ...]
            # Agrupar en pares y ordenar
            pairs = [(color_stops[i], color_stops[i+1]) for i in range(0, len(color_stops), 2)]
            pairs.sort(key=lambda x: x[0])  # Ordenar por quantity
            color_stops = [item for pair in pairs for item in pair]
            
            # Asegurar que el primer stop es 0 con transparencia si no existe
            if color_stops[0] > 0:
                color_stops.insert(0, "rgba(0,0,0,0)")  # color
                color_stops.insert(0, 0.0)  # quantity
            
            layer["paint"]["heatmap-color"] = [
                "interpolate",
                ["linear"],
                ["heatmap-density"]
            ] + color_stops
        else:
            # Colores por defecto si no se encontró ColorMap
            # EXCEPCIÓN: heatmap-color requiere rgba() (no tiene propiedad de opacidad separada)
            layer["paint"]["heatmap-color"] = [
                "interpolate",
                ["linear"],
                ["heatmap-density"],
                0.0, "rgba(0,0,255,0.0)",
                0.2, "rgba(239,192,192,1.0)",
                0.4, "rgba(223,146,146,1.0)",
                0.6, "rgba(208,101,101,1.0)",
                0.8, "rgba(192,55,55,1.0)",
                1.0, "rgba(176,10,10,1.0)"
            ]
        
        return layer
        
    except ET.ParseError as e:
        logger.error(f"Error parsing SLD XML for style {style.id}: {e}")
        return None
    except Exception as e:
        logger.error(f"Error creating heatmap from SLD for style {style.id}: {e}")
        return None


def apply_scale_to_layer(mapbox_layer, minscale, maxscale):
    """
    Escalas de la regla (denominadores de SLD) -> minzoom/maxzoom de la capa Mapbox.

    Usa la conversión logarítmica zoom = log2(559082264.028 / escala), la misma que las
    etiquetas nuevas. La fórmula lineal anterior daba zoom 19 para cualquier escala
    realista, y las reglas con escala solo se veían en el zoom 19.
    MinScaleDenominator (visible si escala >= min) -> maxzoom; MaxScaleDenominator -> minzoom.
    """
    return apply_scale_to_new_label_layer(mapbox_layer, minscale, maxscale)


# =============================================================================
# Etiquetas NUEVAS (TextSymbolizer.options, ver gvsigol_symbology/label_options.py)
# Las etiquetas antiguas (options vacío) siguen usando convert_text_symbolizer.
# Las escalas usan la misma conversión para todas las capas (apply_scale_to_layer).
# =============================================================================
try:
    from gvsigol_symbology import label_options as _label_options
except Exception:  # pragma: no cover - simbología sin soporte de opciones
    _label_options = None

# Denominador de escala del zoom 0 (teselas de 256 px, EPSG:3857, 0,28 mm/píxel)
ZOOM0_SCALE_DENOMINATOR = 559082264.028

# Posición de la etiqueta respecto al punto -> text-anchor (punto de la etiqueta que se ancla)
NEW_LABEL_TEXT_ANCHOR = {
    'top-left': 'bottom-right', 'top': 'bottom', 'top-right': 'bottom-left',
    'left': 'right', 'center': 'center', 'right': 'left',
    'bottom-left': 'top-right', 'bottom': 'top', 'bottom-right': 'top-left',
}


def scale_to_zoom(scale_denominator):
    """Denominador de escala -> nivel de zoom (fórmula logarítmica, con decimales)."""
    return round(math.log2(ZOOM0_SCALE_DENOMINATOR / float(scale_denominator)), 2)


def apply_scale_to_new_label_layer(mapbox_layer, minscale, maxscale):
    """
    Escalas de la regla -> minzoom/maxzoom con la conversión correcta (solo etiquetas nuevas).
    MinScaleDenominator (visible si escala >= min) -> maxzoom; MaxScaleDenominator -> minzoom.
    """
    if minscale and minscale > 0:
        mapbox_layer["maxzoom"] = max(0, min(24, scale_to_zoom(minscale)))
    if maxscale and maxscale > 0:
        mapbox_layer["minzoom"] = max(0, min(24, scale_to_zoom(maxscale)))
    return mapbox_layer


def new_label_options(symbolizer):
    """Opciones normalizadas de una etiqueta, o None si es una etiqueta antigua."""
    if _label_options is None:
        return None
    try:
        return _label_options.of(symbolizer)
    except Exception:
        logger.exception("Opciones de etiqueta ilegibles (TextSymbolizer id=%s): se trata como antigua",
                         getattr(symbolizer, 'id', None))
        return None


def layer_geometry_kind(layer):
    """'point' | 'line' | 'polygon' de la capa (para elegir la colocación de las etiquetas nuevas)."""
    try:
        from gvsigol_symbology import utils as symbology_utils, label_sld
        return label_sld.geometry_kind(symbology_utils.get_geometry_field(layer))
    except Exception:
        return 'point'


def _new_label_part_expression(part):
    """Una parte del contenido -> expresión Mapbox (aproximada para fechas y números sin miles)."""
    if part['type'] == 'text':
        return part['value']
    value = ["get", part['name']]
    if 'number' in part:
        decimals = part['number']['decimals']
        number = ["to-number", value, 0]
        if part['number']['thousands']:
            return ["number-format", number, {"locale": part['number'].get('locale', 'en'),
                                              "min-fraction-digits": decimals, "max-fraction-digits": decimals}]
        factor = 10 ** decimals
        return ["to-string", ["/", ["round", ["*", number, factor]], factor]]
    if 'date' in part:
        return ["to-string", value]
    return value


def convert_new_text_symbolizer(symbolizer, options, layer_id, rule_name, source_layer, geom_kind):
    """
    Etiqueta nueva -> capa 'symbol' de Mapbox con las propiedades que entiende ol-mapbox-style.
    Lo que ol-mapbox-style no traduce (fondo, solapes, prioridad, formato exacto de números y
    fechas) viaja en metadata["gvsigol:label"] para la extensión del SPA (labelExtras.js).
    """
    # Como en las etiquetas antiguas, no se mira is_actived: el editor no lo guarda (queda
    # False en BD) y una etiqueta desactivada no llega a guardarse como regla «_text».
    parts = options['content'].get('parts') or (
        [{'type': 'field', 'name': symbolizer.label}] if symbolizer.label else [])
    if not parts:
        return None

    try:
        size = int(float(symbolizer.font_size)) or 12
    except (TypeError, ValueError):
        size = 12
    if len(parts) == 1:
        text_field = _new_label_part_expression(parts[0])
        if isinstance(text_field, str):
            text_field = ["literal", text_field]
    else:
        text_field = ["concat"] + [_new_label_part_expression(p) for p in parts]

    weight_map = {'normal': 'Regular', 'bold': 'Bold'}
    weight = weight_map.get(str(symbolizer.font_weight or 'normal').lower(), 'Regular')
    font_suffix = weight
    if str(symbolizer.font_style or '').lower() in ('italic', 'oblique'):
        font_suffix += " Italic"

    placement = options['placement']
    layout = {
        "text-field": text_field,
        "text-font": font_stack(symbolizer.font_family, font_suffix),
        "text-size": size,
        "text-allow-overlap": options['priority']['allow_overlap'],
        "text-ignore-placement": False,
        "text-optional": True,
        "text-padding": options['priority']['space_around'],
        "text-max-width": round(placement['wrap'] / float(size), 2) if placement['wrap'] else 1000,
    }
    case = options['content'].get('case', 'none')
    if case in ('upper', 'lower'):
        layout["text-transform"] = 'uppercase' if case == 'upper' else 'lowercase'
    if options['style']['letter_spacing']:
        layout["text-letter-spacing"] = round(options['style']['letter_spacing'] / float(size), 3)

    rotation = placement['rotation']
    if rotation.get('field'):
        layout["text-rotate"] = ["to-number", ["get", rotation['field']], 0]
    elif rotation.get('angle'):
        layout["text-rotate"] = rotation['angle']

    if geom_kind == 'line':
        line = placement['line']
        layout["symbol-placement"] = "line" if line['follow'] else "point"
        if line['follow']:
            layout["text-max-angle"] = line['max_angle']
            layout["text-keep-upright"] = True
            if line['repeat']:
                layout["symbol-spacing"] = line['repeat']
        if line['offset']:
            # PerpendicularOffset (px, positivo = a la izquierda/arriba) -> desplazamiento en em
            layout["text-offset"] = [0, round(-line['offset'] / float(size), 3)]
    elif geom_kind == 'polygon':
        layout["text-anchor"] = "center"
    else:
        point = placement['point']
        layout["text-anchor"] = NEW_LABEL_TEXT_ANCHOR[point['position']]
        if point['dx'] or point['dy']:
            # dx a la derecha, dy hacia arriba (px) -> text-offset en em (y positiva hacia abajo)
            layout["text-offset"] = [round(point['dx'] / float(size), 3), round(-point['dy'] / float(size), 3)]

    if options['priority']['field']:
        # Para renderizadores que lo soporten; en el SPA lo aplica labelExtras.js (metadata)
        layout["symbol-sort-key"] = ["-", 0, ["to-number", ["get", options['priority']['field']], 0]]

    paint = {"text-color": hex_to_rgba(symbolizer.fill) or "rgb(0, 0, 0)"}
    if symbolizer.fill_opacity is not None and symbolizer.fill_opacity < 1.0:
        paint["text-opacity"] = symbolizer.fill_opacity
    halo_opacity = symbolizer.halo_fill_opacity if symbolizer.halo_fill_opacity is not None else 1.0
    if options['style']['halo'] and symbolizer.halo_radius and symbolizer.halo_fill and halo_opacity > 0:
        rgb = hex_to_rgba(symbolizer.halo_fill)
        paint["text-halo-color"] = (rgb.replace('rgb(', 'rgba(').replace(')', ', %s)' % round(halo_opacity, 3))
                                    if halo_opacity < 1.0 and rgb and rgb.startswith('rgb(') else rgb)
        paint["text-halo-width"] = symbolizer.halo_radius

    extras = {"v": 1}
    if options['background']['type'] == 'box':
        bg = options['background']
        extras["background"] = {"fill": bg['fill'], "fillOpacity": bg['fill_opacity'], "stroke": bg['stroke'],
                                "strokeWidth": bg['stroke_width'], "padding": bg['padding']}
    if options['priority']['allow_overlap']:
        extras["allowOverlap"] = True
    if options['priority']['field']:
        extras["priorityField"] = options['priority']['field']
    if any(p['type'] == 'field' and ('number' in p or 'date' in p) for p in parts):
        # labelExtras.js recompone el texto con el formato exacto: necesita también
        # la transformación y el espaciado que ol-mapbox-style aplicaba sobre su texto
        extras["parts"] = parts
        extras["case"] = case
        if "text-letter-spacing" in layout:
            extras["letterSpacing"] = layout["text-letter-spacing"]

    return {
        "id": f"{layer_id}_{rule_name}_label",
        "type": "symbol",
        "source": "gvsigol",
        "source-layer": source_layer,
        "layout": layout,
        "paint": paint,
        "metadata": {"gvsigol:label": extras},
    }


def mark_label_aligned_to_line(mapbox_layer, geom_kind):
    """
    Etiqueta de una capa de líneas que no sigue la línea -> metadata["gvsigol:label"]["alignToLine"].

    GeoServer pone esas etiquetas rectas, en el centro de la línea y giradas según el tramo
    (LinePlacement sin followLine). Mapbox no tiene esa colocación: el visor (labelExtras.js)
    la reproduce con esta marca. Las que siguen la línea (symbol-placement "line") no cambian.
    """
    if geom_kind != 'line' or not mapbox_layer or mapbox_layer.get("type") != "symbol":
        return mapbox_layer
    if (mapbox_layer.get("layout") or {}).get("symbol-placement", "point") != "point":
        return mapbox_layer
    metadata = mapbox_layer.setdefault("metadata", {})
    metadata.setdefault("gvsigol:label", {})["alignToLine"] = True
    return mapbox_layer


def validate_text_layer(layer):
    """
    Valida que una capa de texto (symbol) tiene las propiedades mínimas necesarias.
    
    Args:
        layer: Diccionario con la definición de la capa Mapbox GL
    
    Returns:
        tuple: (is_valid: bool, warnings: list)
    """
    warnings = []
    
    # Solo validar capas de tipo symbol
    if layer.get('type') != 'symbol':
        return True, []
    
    # Si tiene icon-image es un icono, no una etiqueta de texto
    layout = layer.get('layout', {})
    if 'icon-image' in layout:
        return True, []
    
    # Validar text-field (CRÍTICO)
    if 'text-field' not in layout or not layout['text-field']:
        warnings.append(f"Layer {layer.get('id')}: Missing text-field - labels won't render")
        return False, warnings
    
    # Validar text-font (importante para compatibilidad)
    if 'text-font' not in layout:
        warnings.append(f"Layer {layer.get('id')}: Missing text-font, may not render correctly")
    
    # Validar text-size
    if 'text-size' not in layout:
        warnings.append(f"Layer {layer.get('id')}: Missing text-size, using browser default")
    
    # Validar text-color
    paint = layer.get('paint', {})
    if 'text-color' not in paint:
        warnings.append(f"Layer {layer.get('id')}: Missing text-color, using default black")
    
    return True, warnings


def convert_raster_symbolizer(symbolizer, layer_id, rule_name, source_layer):
    """
    Convierte RasterSymbolizer (usado para Mapas de Calor) a capa Mapbox GL (heatmap).
    
    Args:
        symbolizer: RasterSymbolizer con ColorMap
        layer_id: ID de la capa
        rule_name: Nombre de la regla
        source_layer: Nombre del source-layer
    
    Returns:
        dict: Capa Mapbox GL de tipo heatmap
    """
    layer = {
        "id": f"{layer_id}_{rule_name}_heatmap",
        "type": "heatmap",
        "source": "gvsigol",
        "source-layer": source_layer,
        "paint": {}
    }
    
    # Opacidad
    opacity = symbolizer.opacity if symbolizer.opacity is not None else 0.6
    layer["paint"]["heatmap-opacity"] = opacity
    
    # Radio del heatmap (por defecto, se puede ajustar según zoom)
    # En el SLD ejemplo, radiusPixels es 100 por defecto
    # Mapbox usa heatmap-radius que puede variar con el zoom
    layer["paint"]["heatmap-radius"] = [
        "interpolate",
        ["linear"],
        ["zoom"],
        0, 20,
        9, 100,
        22, 200
    ]
    
    # Intensidad del heatmap
    layer["paint"]["heatmap-intensity"] = [
        "interpolate",
        ["linear"],
        ["zoom"],
        0, 1,
        9, 3
    ]
    
    # Peso del heatmap (si hay un campo weight, se usa; si no, todos los puntos tienen peso 1)
    # En el SLD ejemplo, weightAttr es "ogc_fid", pero en Mapbox usamos un campo numérico
    layer["paint"]["heatmap-weight"] = 1.0
    
    # Color del heatmap basado en ColorMap
    if symbolizer.color_map:
        color_map_entries = ColorMapEntry.objects.filter(
            color_map=symbolizer.color_map
        ).order_by('order', 'quantity')
        
        if color_map_entries.exists():
            # Construir la expresión de interpolación de color
            color_stops = []
            
            for entry in color_map_entries:
                # Normalizar quantity a rango 0-1 (heatmap-density va de 0 a 1)
                # Si el quantity máximo es 1.0, usamos directamente
                # Si no, normalizamos
                quantity = float(entry.quantity)
                
                # Obtener opacidad (si la entrada tiene opacity específica, usarla; si no, usar 1.0)
                entry_opacity = entry.opacity if entry.opacity is not None else 1.0
                
                # Convertir color hex a rgb primero
                # Si entry.opacity es 0 o None y el label es "nodata", usar transparencia total
                if entry.label and "nodata" in entry.label.lower():
                    # EXCEPCIÓN: heatmap-color requiere rgba() porque no tiene propiedad de opacidad separada
                    color = "rgba(0,0,0,0)"
                else:
                    color_rgb = hex_to_rgba(entry.color, entry_opacity)
                    
                    # EXCEPCIÓN: Convertir rgb a rgba para heatmap-color
                    # heatmap-color es la única propiedad que requiere rgba() en lugar de rgb() + opacity
                    # Esto es una limitación de la especificación de Mapbox GL Style
                    if color_rgb and color_rgb.startswith('rgb('):
                        # Extraer r,g,b y convertir a rgba
                        match = re.match(r'rgb\((\d+),\s*(\d+),\s*(\d+)\)', color_rgb)
                        if match:
                            r, g, b = match.groups()
                            color = f"rgba({r},{g},{b},{entry_opacity})"
                        else:
                            color = f"rgba(0,0,0,{entry_opacity})"
                    elif color_rgb and color_rgb.startswith('#'):
                        # Convertir hex a rgba
                        hex_color = color_rgb.lstrip('#')
                        if len(hex_color) == 6:
                            r, g, b = tuple(int(hex_color[i:i+2], 16) for i in (0, 2, 4))
                            color = f"rgba({r},{g},{b},{entry_opacity})"
                        else:
                            color = f"rgba(0,0,0,{entry_opacity})"
                    else:
                        color = f"rgba(0,0,0,{entry_opacity})"
                
                # Añadir quantity y color al array (formato: [q1, c1, q2, c2, ...])
                color_stops.append(quantity)
                color_stops.append(color)
            
            if len(color_stops) > 0:
                # Asegurar que el primer stop es 0 con transparencia si no existe
                # Los color_stops están en formato: [quantity1, color1, quantity2, color2, ...]
                # Si el primer quantity no es 0, añadir un stop transparente en 0
                if color_stops[0] > 0:
                    color_stops.insert(0, "rgba(0,0,0,0)")  # color
                    color_stops.insert(0, 0.0)  # quantity
                
                layer["paint"]["heatmap-color"] = [
                    "interpolate",
                    ["linear"],
                    ["heatmap-density"]
                ] + color_stops
            else:
                # Si no hay color_map, usar colores por defecto para heatmap
                # EXCEPCIÓN: heatmap-color requiere rgba() (no tiene propiedad de opacidad separada)
                layer["paint"]["heatmap-color"] = [
                    "interpolate",
                    ["linear"],
                    ["heatmap-density"],
                    0.0, "rgba(0,0,255,0.0)",
                    0.2, "rgba(239,192,192,1.0)",
                    0.4, "rgba(223,146,146,1.0)",
                    0.6, "rgba(208,101,101,1.0)",
                    0.8, "rgba(192,55,55,1.0)",
                    1.0, "rgba(176,10,10,1.0)"
                ]
    
    return layer


def _append_classic(mapbox_style, symbolizers, convert, layer_id, rule_name, source_layer, mapbox_filter, rule):
    '''
    Simbolizadores clásicos de un tipo, en orden de pintado del SLD (mayor order debajo).
    Con más de uno, cada capa Mapbox lleva el id del simbolizador: si no, comparten id y el
    de encima no se distingue.
    '''
    ordered = sorted(list(symbolizers), key=lambda sym: (-(sym.order or 0), sym.pk or 0))
    total = len(ordered)
    for sym in ordered:
        produced = convert(sym, layer_id, rule_name, source_layer)
        if not produced:
            continue
        layers = produced if isinstance(produced, list) else [produced]
        if total > 1:
            token = '_s%s' % (sym.pk or 0)
            for lyr in layers:
                lyr['id'] = '%s%s' % (lyr['id'], token)
        for lyr in layers:
            if mapbox_filter:
                lyr['filter'] = mapbox_filter
            lyr = apply_scale_to_layer(lyr, rule.minscale, rule.maxscale)
            mapbox_style['layers'].append(lyr)


def convert_style_to_mapbox(layer_id, style_id=None, tms_base_url=None, style_obj=None, layer_obj=None):
    """
    Convierte el estilo de una capa de gvSIG Online a formato Mapbox GL Style JSON.
    
    Args:
        layer_id: ID de la capa
        style_id: ID del estilo específico (opcional, si no se pasa usa el default)
        tms_base_url: URL base del servicio TMS (opcional)
        style_obj: Objeto Style (opcional, para evitar consultas adicionales)
        layer_obj: Objeto Layer (opcional, para evitar consultas adicionales)
    
    Returns:
        dict: Estilo Mapbox GL completo
    """
    if layer_obj:
        layer = layer_obj
    else:
        try:
            layer = Layer.objects.get(id=layer_id)
        except Layer.DoesNotExist:
            raise ValueError(f"Layer with id {layer_id} not found")
    
    # Obtener el estilo
    if style_obj:
        style = style_obj
    elif style_id:
        style_layer = StyleLayer.objects.filter(layer=layer, style_id=style_id).first()
        if not style_layer:
            raise ValueError(f"Style {style_id} not found for layer {layer_id}")
        style = style_layer.style
    else:
        style_layer = StyleLayer.objects.filter(layer=layer, style__is_default=True).first()
        if not style_layer:
            style_layer = (StyleLayer.objects.filter(layer=layer)
                           .exclude(style__name__endswith='__tmp').first())
        if not style_layer:
            raise ValueError(f"No style found for layer {layer_id}")
        style = style_layer.style
    
    # Construir source-layer (workspace:layername)
    workspace_name = layer.datastore.workspace.name if layer.datastore and layer.datastore.workspace else ""
    source_layer = f"{workspace_name}:{layer.name}" if workspace_name else layer.name
    
    # Construir URL de tiles
    if tms_base_url:
        tiles_url = f"{tms_base_url}/{source_layer}@EPSG:900913@pbf/{{z}}/{{x}}/{{y}}.pbf"
    else:
        tiles_url = f"/geoserver/gwc/service/tms/1.0.0/{source_layer}@EPSG:900913@pbf/{{z}}/{{x}}/{{y}}.pbf"
    
    # Estructura base del estilo Mapbox
    mapbox_style = {
        "version": 8,
        "name": style.title or style.name,
        "sources": {
            "gvsigol": {
                "type": "vector",
                "tiles": [tiles_url],
                "minzoom": 0,
                "maxzoom": 22
            }
        },
        "layers": []
    }
    
    # Detectar si es un Mapa de Calor (HeatMap)
    # Los estilos tipo "MC" guardan el SLD directamente, no tienen Rule/RasterSymbolizer en BD
    if style.type == 'MC' or (style.sld and 'vec:Heatmap' in style.sld):
        # Es un Mapa de Calor, crear la capa heatmap
        heatmap_layer = create_heatmap_from_sld(style, layer_id, source_layer)
        if heatmap_layer:
            mapbox_style["layers"].append(heatmap_layer)
        return mapbox_style
    
    # Obtener reglas del estilo
    rules = Rule.objects.filter(style=style).order_by('order')
    
    # Si no hay reglas pero el estilo tiene SLD personalizado (tipo "CS" u otro),
    # intentar parsear el SLD directamente
    if not rules.exists():
        if style.sld:
            if style.type == 'CS':
                logger.info(f"Style {style.id} is type CS (Custom SLD) - attempting to parse SLD")
                # Intentar parsear el SLD personalizado
                parsed_layers = parse_sld_to_mapbox(style, layer_id, source_layer)
                if parsed_layers:
                    mapbox_style["layers"].extend(parsed_layers)
                    return mapbox_style
                else:
                    # Si falla el parsing, devolver con metadata
                    logger.warning(f"Failed to parse Custom SLD for style {style.id}")
                    mapbox_style["metadata"] = {
                        "gvsigol:warning": "Custom SLD style - parsing failed",
                        "gvsigol:style_type": style.type,
                        "gvsigol:has_sld": True
                    }
                    return mapbox_style
            else:
                # Otro tipo de estilo sin reglas
                logger.warning(f"Style {style.id} has no rules and type is {style.type}")
        return mapbox_style
    
    geom_kind_cache = {}
    else_filter = mapbox_else_filter(rules) if any(is_else_filter(r.filter) for r in rules) else None
    between_tops = style_between_tops(rules)
    for rule in rules:
        rule_name = rule.name.replace(' ', '_').replace(':', '_')
        
        # Obtener filtro
        logger.debug(f"Rule '{rule.name}' filter value: '{rule.filter}'")
        if is_else_filter(rule.filter):
            mapbox_filter = else_filter
        else:
            mapbox_filter = convert_filter_to_mapbox(rule.filter, between_tops)
        logger.debug(f"Rule '{rule.name}' mapbox_filter: {mapbox_filter}")
        
        # Obtener symbolizers
        mark_symbolizers = MarkSymbolizer.objects.filter(rule=rule)
        line_symbolizers = LineSymbolizer.objects.filter(rule=rule)
        polygon_symbolizers = PolygonSymbolizer.objects.filter(rule=rule)
        text_symbolizers = TextSymbolizer.objects.filter(rule=rule)
        external_graphic_symbolizers = ExternalGraphicSymbolizer.objects.filter(rule=rule)
        raster_symbolizers = RasterSymbolizer.objects.filter(rule=rule)
        
        # Logging detallado para debugging de etiquetas
        logger.info(f"Rule '{rule.name}' (id={rule.id}): found {text_symbolizers.count()} TextSymbolizers")
        if text_symbolizers.exists():
            for ts in text_symbolizers:
                logger.info(f"  - TextSymbolizer id={ts.id}, label='{ts.label}', font_family='{ts.font_family}'")
        
        # Si hay RasterSymbolizer, es un Mapa de Calor (HeatMap)
        # Los Mapas de Calor tienen prioridad sobre otros symbolizers
        if raster_symbolizers.exists():
            for sym in raster_symbolizers:
                lyr = convert_raster_symbolizer(sym, layer_id, rule_name, source_layer)
                if mapbox_filter:
                    lyr["filter"] = mapbox_filter
                lyr = apply_scale_to_layer(lyr, rule.minscale, rule.maxscale)
                mapbox_style["layers"].append(lyr)
            # Si es un heatmap, no procesamos los otros symbolizers
            continue
        
        geometry_symbolizers = list(polygon_symbolizers) + list(line_symbolizers) + list(mark_symbolizers)
        if any(symbol_options.of(sym) is not None for sym in geometry_symbolizers):
            ordered = geometry_symbolizers + list(external_graphic_symbolizers)
            ordered.sort(key=lambda sym: (-(sym.order or 0), sym.pk))
            for sym in ordered:
                for lyr in _convert_any_geometry_symbolizer(sym, layer_id, rule_name, source_layer):
                    if mapbox_filter:
                        lyr["filter"] = mapbox_filter
                    lyr = apply_scale_to_layer(lyr, rule.minscale, rule.maxscale)
                    mapbox_style["layers"].append(lyr)
            polygon_symbolizers = line_symbolizers = mark_symbolizers = external_graphic_symbolizers = []

        _append_classic(mapbox_style, polygon_symbolizers, convert_polygon_symbolizer,
                        layer_id, rule_name, source_layer, mapbox_filter, rule)
        _append_classic(mapbox_style, line_symbolizers, convert_line_symbolizer,
                        layer_id, rule_name, source_layer, mapbox_filter, rule)
        _append_classic(mapbox_style, mark_symbolizers, convert_mark_symbolizer,
                        layer_id, rule_name, source_layer, mapbox_filter, rule)
        _append_classic(mapbox_style, external_graphic_symbolizers, convert_external_graphic_symbolizer,
                        layer_id, rule_name, source_layer, mapbox_filter, rule)
        
        for sym in text_symbolizers:
            label_opts = new_label_options(sym)
            if label_opts is not None:
                # Etiqueta nueva: conversión propia y escala con la fórmula correcta
                if geom_kind_cache.get('kind') is None:
                    geom_kind_cache['kind'] = layer_geometry_kind(layer)
                lyr = convert_new_text_symbolizer(sym, label_opts, layer_id, rule_name, source_layer,
                                                  geom_kind_cache['kind'])
                lyr = mark_label_aligned_to_line(lyr, geom_kind_cache['kind'])
                if lyr:
                    if mapbox_filter:
                        lyr["filter"] = mapbox_filter
                    lyr = apply_scale_to_new_label_layer(lyr, rule.minscale, rule.maxscale)
                    mapbox_style["layers"].append(lyr)
                continue
            lyr = convert_text_symbolizer(sym, layer_id, rule_name, source_layer)
            if lyr:
                # Validar capa de texto antes de añadir
                is_valid, warnings = validate_text_layer(lyr)
                for warning in warnings:
                    logger.warning(warning)
                
                if is_valid:
                    if mapbox_filter:
                        lyr["filter"] = mapbox_filter
                    lyr = apply_scale_to_layer(lyr, rule.minscale, rule.maxscale)
                    if geom_kind_cache.get('kind') is None:
                        geom_kind_cache['kind'] = layer_geometry_kind(layer)
                    lyr = mark_label_aligned_to_line(lyr, geom_kind_cache['kind'])
                    mapbox_style["layers"].append(lyr)
                else:
                    logger.error(f"Skipping invalid text layer: {lyr.get('id')}")
    
    return mapbox_style


# Versión de la conversión. Se guarda en MapboxStyleCache; si la caché es de otra versión
# se regenera, para que los cambios del conversor lleguen sin volver a guardar cada estilo.
# 2: escalas de todas las reglas con la fórmula logarítmica.
# 3: formas de las marcas (iconos SVG) e igualdad tolerante con el tipo en los filtros.
# 4: las imágenes externas nunca se ocultan por colisión (declutter en el visor).
# 5: etiquetas de líneas que no siguen la línea, giradas según el tramo (alignToLine).
# 6: fuentes de las etiquetas con equivalente para el navegador y la negrita conservada.
# 7: guiones en múltiplos del grosor (como WMS) y simbolizadores nuevos de punto, línea y polígono.
# 8: halo de las etiquetas con la opacidad en el alfa del color (sin text-halo-opacity) y sin halo si es 0.
CONVERTER_VERSION = 9


def _convert_any_geometry_symbolizer(sym, layer_id, rule_name, source_layer):
    '''Capas Mapbox de un simbolizador de punto, línea, polígono o imagen (nuevo o antiguo).'''
    options = symbol_options.of(sym)
    if options is not None:
        return convert_new_geometry_symbolizer(sym, options, layer_id, rule_name, source_layer)
    if isinstance(sym, PolygonSymbolizer):
        return convert_polygon_symbolizer(sym, layer_id, rule_name, source_layer)
    if isinstance(sym, LineSymbolizer):
        return [convert_line_symbolizer(sym, layer_id, rule_name, source_layer)]
    if isinstance(sym, MarkSymbolizer):
        return [convert_mark_symbolizer(sym, layer_id, rule_name, source_layer)]
    lyr = convert_external_graphic_symbolizer(sym, layer_id, rule_name, source_layer)
    return [lyr] if lyr else []


def cache_is_current(json_cache):
    """True si el JSON guardado en MapboxStyleCache lo generó esta versión del conversor."""
    return isinstance(json_cache, dict) and json_cache.get("converter_version") == CONVERTER_VERSION


def get_all_styles_for_layer(layer_id, tms_base_url=None, use_cache=True):
    """
    Obtiene todos los estilos de una capa y los convierte a formato Mapbox GL.
    
    Con soporte de caché: si existe MapboxStyleCache para la capa, retorna desde caché.
    Si no existe o use_cache=False, regenera y guarda en caché.
    
    Nueva estructura de respuesta que separa estilo de fuente:
    - tile_url: URL del servicio de tiles (con {z}, {x}, {y} o {-y})
    - source_layer: Nombre real del layer en el MVT
    - crs: Sistema de coordenadas (siempre EPSG:3857 para MVT)
    - minzoom/maxzoom: Niveles de zoom
    - styles: Array de estilos, con el default primero
    
    Args:
        layer_id: ID de la capa
        tms_base_url: URL base del servicio TMS (opcional, se calcula automáticamente)
        use_cache: Si False, fuerza regeneración (útil para debugging). Default: True
    
    Returns:
        dict: {
            "layer_id": int,
            "layer_name": str,
            "workspace": str,
            "tile_url": str,
            "source_layer": str,
            "crs": "EPSG:3857",
            "minzoom": int,
            "maxzoom": int,
            "styles": [
                {
                    "style_id": int,
                    "style_name": str,
                    "style_title": str,
                    "default": bool,
                    "style_type": str,
                    "mapbox_style": dict (sin sources)
                },
                ...
            ]
        }
    """
    # Importar aquí para evitar circular imports
    from gvsigol_symbology.models import MapboxStyleCache
    
    try:
        layer = Layer.objects.get(id=layer_id)
    except Layer.DoesNotExist:
        raise ValueError(f"Layer with id {layer_id} not found")
    
    # Intentar obtener desde caché si use_cache=True
    result = None
    if use_cache:
        try:
            cache = MapboxStyleCache.objects.get(layer=layer)
            if cache_is_current(cache.json_cache):
                logger.info(f"Returning cached Mapbox style for layer {layer_id} (cached at {cache.updated_at})")
                result = cache.json_cache
            else:
                logger.info(f"Cached Mapbox style for layer {layer_id} is from another converter version, regenerating...")
        except MapboxStyleCache.DoesNotExist:
            logger.info(f"No cache found for layer {layer_id}, generating...")
    else:
        logger.info(f"Cache disabled (use_cache=False), regenerating for layer {layer_id}...")
    
    if result is None:
        # Si no hay caché o use_cache=False, generar
        # Validar que la capa tiene datastore y workspace
        if not layer.datastore or not layer.datastore.workspace:
            raise ValueError(f"Layer {layer_id} has no datastore or workspace")
        
        workspace = layer.datastore.workspace
        workspace_name = workspace.name
        
        # Construir la URL de tiles según configuración (GWC vs WMS-MVT)
        tile_url = build_tile_url(layer, workspace)
        
        if not tile_url:
            raise ValueError(f"Layer {layer_id} does not have vector_tile enabled")
        
        # Detectar el source-layer real del MVT parseando un tile
        source_layer = detect_source_layer_from_pbf(tile_url, workspace_name, layer.name)
        
        # Calcular minzoom y maxzoom basados en las escalas de los estilos
        # Por defecto: 0-22 para MVT
        minzoom = 0
        maxzoom = 22
        
        # Obtener todos los StyleLayer asociados a esta capa
        # El estilo por defecto (is_default=True) primero y el resto por orden de creación, como en
        # la administración (por nombre, «_10» quedaba antes que «_3»)
        # Las vistas previas del editor (<nombre>__tmp) no son estilos de la capa
        style_layers = (StyleLayer.objects.filter(layer=layer).exclude(style__name__endswith='__tmp')
                        .select_related('style').order_by('-style__is_default', 'style_id'))
        
        if not style_layers.exists():
            raise ValueError(f"No styles found for layer {layer_id}")
        
        result = {
            "layer_id": layer_id,
            "layer_name": layer.name,
            "workspace": workspace_name,
            "tile_url": tile_url,
            "source_layer": source_layer,
            "crs": "EPSG:3857",
            "minzoom": minzoom,
            "maxzoom": maxzoom,
            "converter_version": CONVERTER_VERSION,
            "styles": []
        }
        
        for style_layer in style_layers:
            style = style_layer.style
            
            # Excluir estilos temporales
            if style.name.endswith('__tmp'):
                continue
            
            try:
                # Convertir el estilo a Mapbox GL
                mapbox_style = convert_style_to_mapbox(
                    layer_id=layer_id,
                    style_obj=style,
                    layer_obj=layer,
                    tms_base_url=tms_base_url
                )
                
                # Normalizar el estilo (rgba -> rgb+opacity, IDs únicos, etc.)
                mapbox_style = normalize_mapbox_style(mapbox_style, style_id=style.id)
                
                # Preparar para OpenLayers: actualizar source-layer, eliminar source
                mapbox_style = prepare_mapbox_style_for_openlayers(mapbox_style, source_layer)
                
                result["styles"].append({
                    "style_id": style.id,
                    "style_name": style.name,
                    "style_title": style.title or style.name,
                    "default": style.is_default,
                    "style_type": style.type,
                    "mapbox_style": mapbox_style
                })
            except Exception as e:
                logger.warning(f"Error converting style {style.id} for layer {layer_id}: {e}")
                # Incluir el estilo aunque falle la conversión, con error
                result["styles"].append({
                    "style_id": style.id,
                    "style_name": style.name,
                    "style_title": style.title or style.name,
                    "default": style.is_default,
                    "style_type": style.type,
                    "mapbox_style": None,
                    "error": str(e)
                })
        
        # Guardar en caché si use_cache=True
        if use_cache:
            try:
                MapboxStyleCache.objects.update_or_create(
                    layer=layer,
                    defaults={'json_cache': result}
                )
                logger.info(f"Cached Mapbox style for layer {layer_id}")
            except Exception as e:
                logger.error(f"Error caching Mapbox style for layer {layer_id}: {e}", exc_info=True)

    # Always attach absolute icon URLs (also for cached payloads) so ExternalGraphic
    # symbols can be resolved via ol-mapbox-style getImage without a sprite sheet.
    try:
        result = dict(result) if result is not None else {}
        result["icons"] = collect_external_graphic_icons(layer)
    except Exception as e:
        logger.warning(f"Could not collect ExternalGraphic icons for layer {layer_id}: {e}")
        if isinstance(result, dict):
            result.setdefault("icons", {})

    return result

