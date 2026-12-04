# -*- coding: utf-8 -*-
'''
Símbolos predefinidos de punto, línea y polígono (catálogo único).

Lo usan los dos editores:
- el de la administración (SymbolPresets.js), que lo recibe incrustado en la página con la
  etiqueta {% symbol_presets_json %} (templatetags/symbology_presets.py);
- el del visor (@scolab/symbology), por la API: GET /symbology/api/v1/presets/.

Reglas del catálogo:
- Cada predefinido se escribe como una lista de simbolizadores en ORDEN DE DIBUJO (el primero,
  debajo). Al publicarlo se convierte al formato de las bibliotecas (editor_service.library_symbols):
  simbolizadores planos ordenados por «order», con order 0 = el de encima.
- Solo usa construcciones validadas en GeoServer 2.28 y en el visor de teselas vectoriales
  (formas de symbol_options.SHAPES, tramas de HATCH_PATTERNS, marcas a lo largo y en los extremos,
  desplazamiento lateral). Las opciones pasan por symbol_options.normalize, así que lo que se
  publica es exactamente lo que se guardaría.
- Los identificadores no se cambian nunca (los E2E y los usuarios los conocen). Los nombres son
  msgid en inglés con msgctxt «symbol preset»; las categorías, con msgctxt «symbol preset category».
- Paletas propias (no copiadas de CORINE, IGN, etc.).
'''
import copy

from django.utils.translation import pgettext

from . import symbol_options as so

CTX = 'symbol preset'
CTX_CATEGORY = 'symbol preset category'

FEATURE_TYPES = ('PointSymbolizer', 'LineSymbolizer', 'PolygonSymbolizer')
SYMBOLIZER_TYPE = {'PointSymbolizer': 'MarkSymbolizer', 'LineSymbolizer': 'LineSymbolizer',
                   'PolygonSymbolizer': 'PolygonSymbolizer'}
KIND = {'PointSymbolizer': 'mark', 'LineSymbolizer': 'line', 'PolygonSymbolizer': 'polygon'}


def _p(text):
    '''Nombre de un predefinido (se traduce al publicar el catálogo, con msgctxt CTX).'''
    return text


def _c(text):
    '''Nombre de una categoría (se traduce al publicar el catálogo, con msgctxt CTX_CATEGORY).'''
    return text


# --- Constructores (mismos valores por defecto que el editor) ------------------------------------

def mark(shape='circle', size=12, fill='#000000', stroke='#000000', stroke_width=1, fill_opacity=1,
         stroke_opacity=1, opacity=1, rotation=0, filled=True, dx=0, dy=0):
    '''
    Marca. Las formas clásicas sin relleno ni desplazamiento se guardan sin opciones (como las del
    editor antiguo); el resto lleva opciones v1 y well_known_name con la forma clásica equivalente.
    '''
    sym = {'opacity': opacity, 'size': size, 'rotation': rotation, 'well_known_name': so.legacy_shape(shape),
           'fill': fill, 'fill_opacity': fill_opacity, 'stroke': stroke, 'stroke_width': stroke_width,
           'stroke_opacity': stroke_opacity, 'stroke_dash_array': 'none', 'options': None}
    if shape not in so.LEGACY_SHAPES or not filled or dx or dy:
        sym['options'] = {'v': 1, 'shape': shape, 'fill': filled, 'displacement': {'x': dx, 'y': dy},
                          'rotation_field': None}
    return sym


def deco(shape, size, color, width=1, fill=None, spacing=None, start=0):
    '''Decoración de línea: marca a lo largo (con spacing) o en un extremo (sin spacing).'''
    d = {'shape': shape, 'size': size, 'stroke': color, 'stroke_width': width, 'fill': fill}
    if spacing is not None:
        d['spacing'] = spacing
        d['start'] = start
    return d


def line(stroke='#000000', width=1, dash='none', opacity=1, cap=None, join=None, offset=0,
         marks=None, start=None, end=None, base=True):
    '''
    Línea. Sin remates, desplazamiento ni decoraciones se guarda sin opciones (simbolizador
    clásico). base=False: solo las decoraciones, sin trazo.
    '''
    sym = {'stroke': stroke, 'stroke_width': width, 'stroke_opacity': opacity, 'stroke_dash_array': dash,
           'options': None}
    if cap or join or offset or marks or start or end or not base:
        sym['options'] = {'v': 1, 'line': base,
                          'stroke': {'linecap': cap or 'butt', 'linejoin': join or 'miter', 'dash_offset': 0,
                                     'offset': offset},
                          'marks': marks, 'start': start, 'end': end}
    return sym


def rline(stroke='#000000', width=1, **kw):
    '''Línea de extremos y uniones redondeados.'''
    kw.setdefault('cap', 'round')
    kw.setdefault('join', 'round')
    return line(stroke, width, **kw)


def poly(fill='#ffffff', stroke='#000000', width=1, fill_opacity=1, stroke_opacity=1, dash='none',
         hatch=None, no_fill=False, join=None):
    '''
    Polígono. hatch=(patrón, color, grosor, separación, con_fondo). no_fill: solo contorno.
    Sin trama, sin «solo contorno» y sin unión especial se guarda sin opciones.
    '''
    sym = {'fill': fill, 'fill_opacity': fill_opacity, 'stroke': stroke, 'stroke_width': width,
           'stroke_opacity': stroke_opacity, 'stroke_dash_array': dash, 'options': None}
    if hatch or no_fill or join:
        if hatch:
            pattern, color, hwidth, spacing, background = hatch
            fill_opts = {'type': 'hatch', 'hatch': {'pattern': pattern, 'color': color, 'width': hwidth,
                                                    'spacing': spacing, 'background': background}}
        else:
            fill_opts = {'type': 'none'} if no_fill else {'type': 'solid'}
        sym['options'] = {'v': 1, 'fill': fill_opts,
                          'stroke': {'linecap': 'butt', 'linejoin': join or 'miter', 'dash_offset': 0}}
    return sym


# --- Categorías (en el orden en que se muestran) --------------------------------------------------

CATEGORIES = {
    'PointSymbolizer': [
        ('general', _c('General')),
        ('status', _c('Status and incidents')),
        ('services', _c('Urban services')),
        ('nature', _c('Natural environment')),
        ('topography', _c('Topography')),
        ('direction', _c('Direction')),
    ],
    'LineSymbolizer': [
        ('transport', _c('Transport')),
        ('hydrography', _c('Hydrography')),
        ('networks', _c('Utility networks')),
        ('boundaries', _c('Boundaries')),
        ('relief', _c('Relief')),
        ('routes', _c('Routes and flows')),
        ('general', _c('General')),
    ],
    'PolygonSymbolizer': [
        ('land_use', _c('Land use')),
        ('planning', _c('Urban planning')),
        ('risk', _c('Risks and constraints')),
        ('cadastre', _c('Cadastre')),
        ('highlight', _c('Highlight')),
    ],
}

# --- Catálogo: (id, categoría, nombre, simbolizadores en orden de dibujo) -------------------------

_CATALOG = {
    'PointSymbolizer': [
        # General (los 6 primeros ya existían)
        ('poi', 'general', _p('Point of interest'), [
            mark(size=14, fill='#ffffff', stroke='#2c3e50', stroke_width=1.5),
            mark(size=6, fill='#e74c3c', stroke_width=0)]),
        ('target', 'general', _p('Target'), [
            mark(size=16, fill='#ffffff', fill_opacity=0, stroke='#c0392b', stroke_width=2),
            mark(size=4, fill='#c0392b', stroke_width=0)]),
        ('star', 'general', _p('Highlighted star'), [
            mark('star', 18, fill='#f1c40f', stroke='#7d6608')]),
        ('diamond', 'general', _p('Diamond'), [
            mark('qgis://diamond', 14, fill='#f39c12', stroke='#7e5109')]),
        ('hexagon', 'general', _p('Hexagon'), [
            mark('qgis://hexagon', 14, fill='#16a085', stroke='#0b5345')]),
        ('cross', 'general', _p('X mark'), [
            mark('x', 12, fill='#c0392b', stroke='#ffffff')]),
        ('pin', 'general', _p('Pin'), [
            mark('triangle', 10, fill='#c0392b', stroke='#c0392b', rotation=180, dy=4),
            mark(size=16, fill='#c0392b', stroke='#ffffff', stroke_width=1.5, dy=12),
            mark(size=5, fill='#ffffff', stroke_width=0, dy=12)]),
        ('dot', 'general', _p('Small dot'), [
            mark(size=7, fill='#2c3e50', stroke='#ffffff', stroke_width=1)]),
        ('halo_point', 'general', _p('Point with halo'), [
            mark(size=18, fill='#1f6fb2', fill_opacity=0.25, stroke_width=0),
            mark(size=9, fill='#1f6fb2', stroke='#ffffff', stroke_width=1.5)]),
        ('square_point', 'general', _p('Square'), [
            mark('square', 12, fill='#2980b9', stroke='#1b4f72')]),
        ('pentagon', 'general', _p('Pentagon'), [
            mark('qgis://pentagon', 14, fill='#8e44ad', stroke='#4a235a')]),

        # Estado e incidencias
        ('status_ok', 'status', _p('Status: correct'), [
            mark(size=14, fill='#27ae60', stroke='#ffffff', stroke_width=2)]),
        ('status_pending', 'status', _p('Status: pending'), [
            mark(size=14, fill='#f39c12', stroke='#ffffff', stroke_width=2)]),
        ('status_critical', 'status', _p('Status: critical'), [
            mark(size=14, fill='#c0392b', stroke='#ffffff', stroke_width=2)]),
        ('status_inactive', 'status', _p('Status: inactive'), [
            mark(size=12, fill='#bdc3c7', stroke='#7f8c8d', stroke_width=1)]),
        ('warning', 'status', _p('Warning'), [
            mark('qgis://equilateral_triangle', 18, fill='#f1c40f', stroke='#7d6608', stroke_width=1.5),
            mark(size=3, fill='#1c2833', stroke_width=0, dy=-3)]),
        ('incident', 'status', _p('Incident'), [
            mark('qgis://diamond', 16, fill='#e67e22', stroke='#ffffff', stroke_width=1.5),
            mark(size=4, fill='#ffffff', stroke_width=0)]),
        ('resolved', 'status', _p('Resolved'), [
            mark(size=14, fill='#ffffff', stroke='#27ae60', stroke_width=2),
            mark(size=6, fill='#27ae60', stroke_width=0)]),

        # Servicios urbanos
        ('hydrant', 'services', _p('Fire hydrant'), [
            mark('square', 13, fill='#c0392b', stroke='#7b241c'),
            mark('cross', 9, fill='#ffffff', stroke='#ffffff', stroke_width=0)]),
        ('manhole', 'services', _p('Manhole'), [
            mark(size=13, fill='#aab7b8', stroke='#2c3e50'),
            mark('x', 8, fill='#2c3e50', stroke='#2c3e50', stroke_width=0)]),
        ('streetlight', 'services', _p('Street light'), [
            mark(size=13, fill='#fff3b0', stroke='#b7950b', stroke_width=1.5),
            mark(size=5, fill='#f1c40f', stroke_width=0)]),
        ('container', 'services', _p('Waste container'), [
            mark('qgis://rectangle', 13, fill='#27ae60', stroke='#145a32')]),
        ('bus_stop', 'services', _p('Bus stop'), [
            mark('square', 14, fill='#1f6fb2', stroke='#ffffff', stroke_width=1.5),
            mark(size=5, fill='#ffffff', stroke_width=0)]),
        ('antenna', 'services', _p('Antenna'), [
            mark('triangle', 15, fill='#6c3483', stroke='#6c3483', stroke_width=1.5, filled=False),
            mark(size=4, fill='#6c3483', stroke_width=0)]),
        ('utility_pole', 'services', _p('Utility pole'), [
            mark('square', 11, fill='#ffffff', stroke='#555555'),
            mark('x', 9, fill='#555555', stroke='#555555', stroke_width=0)]),

        # Medio natural
        ('tree', 'nature', _p('Tree'), [
            mark(size=12, fill='#52a447', stroke='#1e5631'),
            mark(size=3, fill='#6e4b1f', stroke_width=0)]),
        ('notable_tree', 'nature', _p('Notable tree'), [
            mark(size=20, fill='#a9dfbf', fill_opacity=0.6, stroke='#1e8449'),
            mark('star', 13, fill='#1e8449', stroke='#145a32', stroke_width=0.5)]),
        ('spring', 'nature', _p('Spring'), [
            mark(size=14, fill='#aed6f1', stroke='#1f618d', stroke_width=1.5),
            mark(size=5, fill='#1f618d', stroke_width=0)]),
        ('water_well', 'nature', _p('Water well'), [
            mark(size=14, fill='#ffffff', stroke='#1f618d', stroke_width=2),
            mark('cross', 8, fill='#1f618d', stroke='#1f618d', stroke_width=0)]),
        ('fire', 'nature', _p('Fire'), [
            mark('star', 18, fill='#e74c3c', stroke='#f39c12', stroke_width=1.5)]),

        # Topografía
        ('geodesic', 'topography', _p('Survey point'), [
            mark('triangle', 16, fill='#ffffff', stroke='#000000', stroke_width=1.5),
            mark(size=4, fill='#000000', stroke_width=0)]),
        ('spot_height', 'topography', _p('Spot height'), [
            mark('shape://plus', 9, stroke='#000000', stroke_width=1.2)]),
        ('control_point', 'topography', _p('Control point'), [
            mark(size=14, stroke='#c0392b', stroke_width=1.5, filled=False),
            mark('shape://plus', 14, stroke='#c0392b', stroke_width=1)]),
        ('boundary_marker', 'topography', _p('Boundary marker'), [
            mark('square', 10, fill='#ffffff', stroke='#000000', stroke_width=1.5),
            mark('square', 3, fill='#000000', stroke_width=0)]),
        ('peak', 'topography', _p('Peak'), [
            mark('triangle', 12, fill='#6e2c00', stroke='#6e2c00')]),

        # Dirección
        ('north', 'direction', _p('North arrow'), [
            mark('extshape://narrow', 20, fill='#2c3e50', stroke='#2c3e50')]),
        ('oriented_arrow', 'direction', _p('Oriented arrow'), [
            mark('extshape://sarrow', 16, fill='#2c3e50', stroke='#2c3e50')]),
        ('arrowhead', 'direction', _p('Arrowhead'), [
            mark('qgis://arrowhead', 14, fill='#2c3e50', stroke='#2c3e50', stroke_width=2)]),
        ('start_point', 'direction', _p('Start point'), [
            mark(size=14, fill='#27ae60', stroke='#ffffff', stroke_width=2)]),
        ('end_point', 'direction', _p('End point'), [
            mark('square', 13, fill='#c0392b', stroke='#ffffff', stroke_width=2)]),
    ],

    'LineSymbolizer': [
        # Transporte (los 6 primeros ya existían)
        ('main_road', 'transport', _p('Main road'), [
            rline('#8a5a00', 7), rline('#f6c342', 5)]),
        ('secondary_road', 'transport', _p('Secondary road'), [
            rline('#6b6b6b', 5), rline('#ffffff', 3)]),
        ('track', 'transport', _p('Track'), [
            line('#8b5a2b', 1.5, dash='6 3')]),
        ('path', 'transport', _p('Footpath'), [
            rline('#8b5a2b', 1, dash='2 3')]),
        ('railway', 'transport', _p('Railway'), [
            line('#333333', 1.5, marks=deco('shape://vertline', 8, '#333333', 1.5, spacing=7))]),
        ('railway_classic', 'transport', _p('Railway (classic)'), [
            line('#333333', 4), line('#ffffff', 2, dash='10 10')]),
        ('motorway', 'transport', _p('Motorway'), [
            rline('#7b1e1e', 9), rline('#e3655b', 7), line('#ffffff', 1, dash='8 8')]),
        ('street', 'transport', _p('Street'), [
            rline('#c7c7c7', 6), rline('#ffffff', 4.5)]),
        ('cycle_lane', 'transport', _p('Cycle lane'), [
            rline('#ffffff', 4), line('#1e8449', 2, dash='6 4')]),
        ('drove_road', 'transport', _p('Drove road'), [
            rline('#c8a165', 10, opacity=0.35), line('#8b5a2b', 1, dash='4 2 1 2')]),
        ('tram', 'transport', _p('Tram'), [
            line('#6c3483', 1.5, marks=deco('shape://vertline', 6, '#6c3483', 1.5, spacing=14))]),
        ('high_speed_rail', 'transport', _p('High-speed railway'), [
            line('#922b21', 5), line('#ffffff', 3, dash='12 12')]),
        ('metro', 'transport', _p('Underground line'), [
            line('#2471a3', 2, dash='8 4')]),

        # Hidrografía
        ('river', 'hydrography', _p('River'), [
            rline('#3a7dc9', 2.5)]),
        ('river_flow', 'hydrography', _p('River with flow direction'), [
            rline('#3a7dc9', 2, marks=deco('shape://carrow', 11, '#1f5f9e', 1, '#1f5f9e', spacing=50, start=25))]),
        ('canal', 'hydrography', _p('Canal'), [
            line('#3a7dc9', 4), line('#bcd9f5', 2)]),
        ('major_river', 'hydrography', _p('Major river'), [
            rline('#bcd9f5', 7), rline('#3a7dc9', 3)]),
        ('intermittent_stream', 'hydrography', _p('Intermittent stream'), [
            line('#3a7dc9', 1.5, dash='8 4')]),
        ('irrigation_ditch', 'hydrography', _p('Irrigation ditch'), [
            line('#2e86c1', 1.2, marks=deco('shape://vertline', 5, '#2e86c1', 1, spacing=10))]),

        # Redes de servicios
        ('power_line', 'networks', _p('Power line'), [
            line('#555555', 1, marks=deco('circle', 4, '#555555', 0, '#555555', spacing=36, start=18))]),
        ('high_voltage', 'networks', _p('High-voltage line'), [
            line('#c0392b', 1.5, marks=deco('shape://times', 8, '#c0392b', 1.5, spacing=40, start=20))]),
        ('low_voltage', 'networks', _p('Low-voltage line'), [
            line('#e67e22', 1, dash='6 3')]),
        ('water_supply', 'networks', _p('Water supply pipe'), [
            line('#1f618d', 1.5, marks=deco('circle', 5, '#1f618d', 1, '#ffffff', spacing=30, start=15))]),
        ('sewer', 'networks', _p('Sewer'), [
            line('#6e4b1f', 1.5, marks=deco('shape://carrow', 8, '#6e4b1f', 1, '#6e4b1f', spacing=40, start=20))]),
        ('gas_pipe', 'networks', _p('Gas pipe'), [
            line('#d4ac0d', 2, marks=deco('shape://vertline', 8, '#9a7d0a', 1.5, spacing=25))]),
        ('telecom', 'networks', _p('Telecommunications'), [
            line('#7d3c98', 1, dash='4 2'),
            line('#7d3c98', 1, base=False, marks=deco('circle', 4, '#7d3c98', 0, '#7d3c98', spacing=24, start=12))]),

        # Límites
        ('admin_boundary', 'boundaries', _p('Administrative boundary'), [
            rline('#8e44ad', 8, opacity=0.25), line('#8e44ad', 1.5, dash='10 4 2 4')]),
        ('municipal_boundary', 'boundaries', _p('Municipal boundary'), [
            line('#555555', 1.2, dash='6 3 1 3')]),
        ('national_border', 'boundaries', _p('National border'), [
            rline('#6c3483', 10, opacity=0.25), line('#4a235a', 2, dash='12 4 2 4 2 4')]),
        ('provincial_boundary', 'boundaries', _p('Provincial boundary'), [
            line('#6c3483', 1.5, dash='10 3 2 3 2 3')]),
        ('public_domain', 'boundaries', _p('Public domain boundary'), [
            line('#1f618d', 1.5, dash='10 4 2 4')]),
        ('protected_boundary', 'boundaries', _p('Protected area boundary'), [
            rline('#27ae60', 6, opacity=0.3), line('#1e8449', 1.5, dash='8 4')]),
        ('parcel_boundary', 'boundaries', _p('Parcel boundary'), [
            line('#b03a2e', 0.8)]),

        # Relieve
        ('contour_index', 'relief', _p('Index contour'), [
            rline('#8b5a2b', 1.2)]),
        ('contour', 'relief', _p('Contour line'), [
            rline('#8b5a2b', 0.5, opacity=0.8)]),
        ('embankment', 'relief', _p('Embankment'), [
            line('#6e4b1f', 1, marks=deco('triangle', 6, '#6e4b1f', 0, '#6e4b1f', spacing=10))]),
        ('wall', 'relief', _p('Wall'), [
            line('#616a6b', 3), line('#d5d8dc', 1)]),
        ('fault', 'relief', _p('Geological fault'), [
            line('#c0392b', 1.5, marks=deco('shape://vertline', 6, '#c0392b', 1.5, spacing=15))]),

        # Rutas y flujos
        ('flow_arrow', 'routes', _p('Line with end arrow'), [
            rline('#2c3e50', 2, end=deco('shape://carrow', 12, '#2c3e50', 1, '#2c3e50'))]),
        ('route', 'routes', _p('Route'), [
            rline('#ffffff', 6, opacity=0.9), rline('#e67e22', 3)]),
        ('planned_route', 'routes', _p('Planned route'), [
            rline('#ffffff', 5), line('#2980b9', 2.5, dash='6 4')]),
        ('direction_arrows', 'routes', _p('Line with direction arrows'), [
            line('#2c3e50', 1.5, marks=deco('shape://oarrow', 8, '#2c3e50', 1.5, spacing=40, start=20))]),
        ('gps_track', 'routes', _p('GPS track'), [
            rline('#e74c3c', 2, opacity=0.8),
            line('#e74c3c', 1, base=False, marks=deco('circle', 5, '#e74c3c', 1, '#ffffff', spacing=25, start=12))]),

        # General
        ('fence', 'general', _p('Fence'), [
            line('#6d4c41', 1, marks=deco('x', 6, '#6d4c41', 0, '#6d4c41', spacing=12, start=6))]),
        ('double_line', 'general', _p('Double line'), [
            line('#444444', 1, join='round', offset=3), line('#444444', 1, join='round', offset=-3)]),
    ],

    'PolygonSymbolizer': [
        # Usos del suelo (los 5 primeros ya existían)
        ('building', 'land_use', _p('Building'), [
            poly('#d9d0c9', '#a89f97')]),
        ('water', 'land_use', _p('Water body'), [
            poly('#a6cee3', '#1f78b4')]),
        ('green_area', 'land_use', _p('Green area'), [
            poly('#c7e9c0', '#41ab5d')]),
        ('vegetation', 'land_use', _p('Vegetation'), [
            poly('#e5f5e0', '#2e7d32', 0.5, hatch=('dots', '#2e7d32', 1, 10, True))]),
        ('crops', 'land_use', _p('Crops'), [
            poly('#f5ecd7', '#9c7a3c', hatch=('horline', '#9c7a3c', 1, 8, True))]),
        ('residential', 'land_use', _p('Residential'), [
            poly('#f4c7a1', '#c0826a', 0.5)]),
        ('industrial', 'land_use', _p('Industrial'), [
            poly('#d7bde2', '#8e44ad', 0.5)]),
        ('commercial', 'land_use', _p('Commercial'), [
            poly('#f5b7b1', '#c0392b', 0.5)]),
        ('facilities', 'land_use', _p('Public facilities'), [
            poly('#f9e79f', '#b7950b', 0.5)]),
        ('irrigated', 'land_use', _p('Irrigated land'), [
            poly('#d5f5e3', '#27ae60', 0.5, hatch=('vertline', '#27ae60', 1, 6, True))]),
        ('vineyard', 'land_use', _p('Vineyard'), [
            poly('#f2e1ea', '#7d3c98', 0.5, hatch=('dots', '#7d3c98', 1.5, 7, True))]),
        ('olive_grove', 'land_use', _p('Olive grove'), [
            poly('#eef3d2', '#808b37', 0.5, hatch=('dots', '#808b37', 2, 10, True))]),
        ('orchard', 'land_use', _p('Orchard'), [
            poly('#e8f8e0', '#58a55c', 0.5, hatch=('plus', '#58a55c', 1, 10, True))]),
        ('forest', 'land_use', _p('Forest'), [
            poly('#a9d18e', '#1e5631', 0.5, hatch=('dots', '#1e5631', 2, 8, True))]),
        ('scrubland', 'land_use', _p('Scrubland'), [
            poly('#e6efc4', '#6b8e23', 0.5, hatch=('dots', '#6b8e23', 1, 12, True))]),
        ('grassland', 'land_use', _p('Grassland'), [
            poly('#edf7d4', '#a3c46a', 0.5)]),
        ('beach', 'land_use', _p('Beach or sand'), [
            poly('#fbeec1', '#c9a54a', 0.5, hatch=('dots', '#c9a54a', 1, 6, True))]),
        ('wetland', 'land_use', _p('Wetland'), [
            poly('#d6eaf8', '#2e86c1', 0.5, hatch=('horline', '#2e86c1', 1, 6, True))]),
        ('bare_rock', 'land_use', _p('Bare rock'), [
            poly('#d5d8dc', '#85929e', 0.5, hatch=('backslash', '#85929e', 0.5, 6, True))]),

        # Planeamiento urbanístico
        ('urban_land', 'planning', _p('Urban land'), [
            poly('#f1948a', '#922b21', fill_opacity=0.5)]),
        ('developable_land', 'planning', _p('Developable land'), [
            poly('#f8c471', '#b9770e', fill_opacity=0.5)]),
        ('rural_land', 'planning', _p('Non-developable land'), [
            poly('#d4efdf', '#27ae60', fill_opacity=0.5)]),
        ('protected_rural_land', 'planning', _p('Protected non-developable land'), [
            poly('#d4efdf', '#1e8449', hatch=('slash', '#1e8449', 1, 8, True))]),
        ('road_space', 'planning', _p('Road space'), [
            poly('#ffffff', '#7f8c8d', 0.8)]),

        # Riesgos y afecciones (los 3 primeros ya existían)
        ('flood_zone', 'risk', _p('Flood zone'), [
            poly('#dceefb', '#2a7ab9', fill_opacity=0.6, hatch=('backslash', '#2a7ab9', 1, 8, True))]),
        ('protected_area', 'risk', _p('Protected area'), [
            poly('#ffffff', '#2e7d32', 2, dash='8 4', hatch=('slash', '#2e7d32', 1, 10, False))]),
        ('restricted_area', 'risk', _p('Restricted area'), [
            poly('#ffffff', '#c62828', 1.5, hatch=('times', '#c62828', 1, 12, False))]),
        ('flood_low', 'risk', _p('Flood hazard: low'), [
            poly('#d6eaf8', '#5dade2', fill_opacity=0.6, hatch=('backslash', '#5dade2', 0.5, 12, True))]),
        ('flood_medium', 'risk', _p('Flood hazard: medium'), [
            poly('#aed6f1', '#2e86c1', fill_opacity=0.6, hatch=('backslash', '#2e86c1', 1, 8, True))]),
        ('flood_high', 'risk', _p('Flood hazard: high'), [
            poly('#85c1e9', '#1b4f72', fill_opacity=0.6, hatch=('times', '#1b4f72', 1, 6, True))]),
        ('fire_risk', 'risk', _p('Fire risk'), [
            poly('#fadbd8', '#c0392b', fill_opacity=0.6, hatch=('slash', '#c0392b', 1, 8, True))]),
        ('easement', 'risk', _p('Easement zone'), [
            poly('#ffffff', '#566573', dash='6 3', hatch=('slash', '#7f8c8d', 0.5, 6, False))]),
        ('works_zone', 'risk', _p('Works zone'), [
            poly('#f7dc6f', '#1c2833', 1.5, hatch=('slash', '#1c2833', 2, 10, True))]),

        # Catastro (los 2 primeros ya existían)
        ('parcel', 'cadastre', _p('Parcel outline'), [
            poly('#ffffff', '#b03a2e', no_fill=True)]),
        ('dashed_area', 'cadastre', _p('Dashed outline'), [
            poly('#ffffff', '#34495e', 2, dash='10 5', no_fill=True, join='round')]),
        ('subparcel', 'cadastre', _p('Subparcel'), [
            poly('#ffffff', '#b03a2e', 0.6, dash='4 2', no_fill=True)]),
        ('urban_block', 'cadastre', _p('Urban block'), [
            poly('#f2f3f4', '#626567')]),

        # Resalte
        ('selection', 'highlight', _p('Selection'), [
            poly('#f7dc6f', '#f1c40f', 3, fill_opacity=0.35, join='round')]),
        ('halo_outline', 'highlight', _p('Outline with halo'), [
            poly('#ffffff', '#f39c12', 8, stroke_opacity=0.3, no_fill=True, join='round'),
            poly('#ffffff', '#d35400', 2, no_fill=True, join='round')]),
        ('buffer', 'highlight', _p('Buffer area'), [
            poly('#85c1e9', '#2874a6', 1.5, fill_opacity=0.25, dash='6 4')]),
    ],
}


def _publish_symbolizers(feature_type, draw_order):
    '''Orden de dibujo -> simbolizadores planos ordenados por order (0 = el de encima).'''
    n = len(draw_order)
    out = []
    for i, sym in enumerate(draw_order):
        plain = copy.deepcopy(sym)
        plain['type'] = SYMBOLIZER_TYPE[feature_type]
        plain['order'] = n - 1 - i
        plain['options'] = so.normalize(KIND[feature_type], plain['options']) if plain['options'] else None
        out.append(plain)
    out.sort(key=lambda s: s['order'])
    return out


def catalog(feature_type=None):
    '''
    Catálogo traducido al idioma activo:
    {feature_type: {'categories': [{'id', 'name'}], 'presets': [{'id', 'category', 'name', 'symbolizers'}]}}
    Con feature_type solo se devuelve ese tipo (o un dict vacío si no tiene predefinidos).
    '''
    types = FEATURE_TYPES if feature_type is None else [t for t in FEATURE_TYPES if t == feature_type]
    out = {}
    for ftype in types:
        out[ftype] = {
            'categories': [{'id': cid, 'name': pgettext(CTX_CATEGORY, name)} for cid, name in CATEGORIES[ftype]],
            'presets': [{'id': pid, 'category': cat, 'name': pgettext(CTX, name),
                         'symbolizers': _publish_symbolizers(ftype, syms)}
                        for pid, cat, name, syms in _CATALOG[ftype]],
        }
    return out


def msgids():
    '''(contexto, msgid) de todos los textos del catálogo (para comprobar las traducciones).'''
    out = []
    for ftype in FEATURE_TYPES:
        out += [(CTX_CATEGORY, name) for _cid, name in CATEGORIES[ftype]]
        out += [(CTX, entry[2]) for entry in _CATALOG[ftype]]
    return out
