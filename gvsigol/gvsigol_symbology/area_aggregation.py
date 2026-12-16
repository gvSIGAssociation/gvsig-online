# -*- coding: utf-8 -*-
'''
Estilo «Agrupación por áreas» (Style.type = 'AG').

Un estilo de una capa de puntos que, por rangos de escala (niveles), pinta los polígonos de otra
capa (regiones, municipios...) con el valor agregado de los puntos: recuento, suma, media...
La configuración va en Style.options (JSON, ver normalize). La parte de los puntos es un símbolo
único normal (reglas y SLD publicados en GeoServer) que el servidor limita a las escalas más
cercanas que cualquier nivel. Las coropletas solo las pinta el visor, con la API
`area-aggregation/` de gvsigol_plugin_featureapi; el WMS externo ve solo los puntos.

Aquí: validación de la configuración, cálculo de los cortes de clase y capas que pueden
servir de zonas. Sin acceso a GeoServer.
'''
import logging
import json
import math
import re

from django.utils.translation import gettext as _

VERSION = 1
OPERATIONS = ('count', 'sum', 'avg', 'min', 'max')
METHODS = ('quantile', 'equal', 'jenks')
BREAKS_MODES = ('fixed', 'dynamic')
SPATIAL_RELATIONS = ('within', 'intersects')
MIN_CLASSES = 2
MAX_CLASSES = 9
MAX_LEVELS = 6
DEFAULT_CELL_SIZE = 40
CLUSTER_RULE_PREFIX = 'agcluster_'
LEVEL_ZONES = 'zones'
LEVEL_CLUSTER = 'cluster'
DEFAULT_COLORS = ['#ffffcc', '#a1dab4', '#41b6c4', '#2c7fb8', '#253494']

COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')
IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
# Puntos de un estilo sin escala libre (todos los niveles llegan a la escala más cercana)
NEVER_SCALE = 1


class AggregationError(ValueError):
    '''Configuración no válida (el mensaje va traducido, para el usuario).'''


def _ident(value, label, required=True):
    if value in (None, ''):
        if required:
            raise AggregationError(_('Missing field: %s') % label)
        return None
    value = str(value)
    if not IDENT_RE.match(value):
        raise AggregationError(_('Invalid field name: %s') % value)
    return value


def _scale(value):
    '''Denominador de escala; None o negativo = sin límite.'''
    if value in (None, ''):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise AggregationError(_('Invalid scale'))
    if value < 0:
        return None
    if math.isnan(value) or math.isinf(value):
        raise AggregationError(_('Invalid scale'))
    return int(value) if value == int(value) else value


def _color(value, default):
    if value in (None, ''):
        return default
    if not isinstance(value, str) or not COLOR_RE.match(value):
        raise AggregationError(_('Invalid color: %s') % value)
    return value.lower()


def _number(value, default, minimum, maximum):
    if value in (None, ''):
        return default
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise AggregationError(_('Invalid number: %s') % value)
    if math.isnan(value) or value < minimum or value > maximum:
        raise AggregationError(_('Invalid number: %s') % value)
    return int(value) if value == int(value) else value


def _scales(raw, index):
    min_scale = _scale(raw.get('min_scale'))
    max_scale = _scale(raw.get('max_scale'))
    if min_scale is not None and max_scale is not None and min_scale >= max_scale:
        raise AggregationError(_('Level %d: the minimum scale must be smaller than the maximum') % (index + 1))
    return min_scale, max_scale


def _title(raw):
    title = raw.get('title')
    return str(title)[:200] if title not in (None, '') else ''


def _breaks(raw):
    '''Cortes de una agrupación de puntos (calculados al guardar, ver cluster_breaks).'''
    if not isinstance(raw, list):
        return []
    out = []
    for v in raw[:MAX_CLASSES + 1]:
        try:
            v = int(v)
        except (TypeError, ValueError):
            return []
        if v < 2 or (out and v < out[-1]):
            return []
        out.append(v)
    return out


def _cluster_level(raw, index):
    '''
    Nivel de agrupación de puntos cercanos (gs:PointStacker en GeoServer, no lo pinta el visor):
    círculos con el número de puntos, coloreados con la clasificación.
    '''
    min_scale, max_scale = _scales(raw, index)
    if min_scale is None or min_scale <= 0:
        raise AggregationError(_('Level %d: point clustering needs a minimum scale (closer, the points are shown one by one)') % (index + 1))
    return {
        'type': LEVEL_CLUSTER,
        'title': _title(raw),
        'cell_size': int(_number(raw.get('cell_size'), DEFAULT_CELL_SIZE, 5, 200)),
        'min_scale': min_scale,
        'max_scale': max_scale,
        'breaks': _breaks(raw.get('breaks')),
    }


def _level(raw, index):
    if not isinstance(raw, dict):
        raise AggregationError(_('Invalid aggregation level'))
    if raw.get('type') == LEVEL_CLUSTER:
        return _cluster_level(raw, index)
    try:
        zone_layer_id = int(raw.get('zone_layer_id'))
    except (TypeError, ValueError):
        raise AggregationError(_('Level %d: choose the zone layer') % (index + 1))
    point_key = _ident(raw.get('point_key'), 'point_key', required=False)
    relation = raw.get('spatial_relation') or 'intersects'
    if relation not in SPATIAL_RELATIONS:
        raise AggregationError(_('Invalid spatial relation'))
    min_scale, max_scale = _scales(raw, index)
    return {
        'type': LEVEL_ZONES,
        'title': _title(raw),
        'zone_layer_id': zone_layer_id,
        'zone_key': _ident(raw.get('zone_key'), 'zone_key'),
        'point_key': point_key,
        'spatial_relation': None if point_key else relation,
        'label_field': _ident(raw.get('label_field'), 'label_field', required=False),
        'min_scale': min_scale,
        'max_scale': max_scale,
    }


def normalize(raw):
    '''
    Configuración del visor -> configuración guardada (lista blanca, valores por defecto).
    Lanza AggregationError con un mensaje para el usuario.
    '''
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise AggregationError(_('Invalid aggregation configuration'))
    if not isinstance(raw, dict):
        raise AggregationError(_('Invalid aggregation configuration'))
    operation = raw.get('operation') or 'count'
    if operation not in OPERATIONS:
        raise AggregationError(_('Invalid operation: %s') % operation)
    value_field = _ident(raw.get('value_field'), 'value_field', required=operation != 'count')
    if operation == 'count':
        value_field = None

    cls = raw.get('classification') or {}
    if not isinstance(cls, dict):
        raise AggregationError(_('Invalid classification'))
    method = cls.get('method') or 'quantile'
    if method not in METHODS:
        raise AggregationError(_('Invalid classification method: %s') % method)
    classes = int(_number(cls.get('classes'), len(DEFAULT_COLORS), MIN_CLASSES, MAX_CLASSES))
    breaks_mode = cls.get('breaks_mode') or 'fixed'
    if breaks_mode not in BREAKS_MODES:
        raise AggregationError(_('Invalid classification'))
    colors = cls.get('colors')
    if colors in (None, []):
        colors = interpolate_colors(DEFAULT_COLORS, classes)
    if not isinstance(colors, list) or len(colors) != classes:
        raise AggregationError(_('There must be one color per class'))
    colors = [_color(c, None) for c in colors]

    levels = raw.get('levels')
    if not isinstance(levels, list) or not levels:
        raise AggregationError(_('Add at least one aggregation level'))
    if len(levels) > MAX_LEVELS:
        raise AggregationError(_('Too many aggregation levels'))

    config = {
        'version': VERSION,
        'operation': operation,
        'value_field': value_field,
        'classification': {
            'method': method,
            'classes': classes,
            'breaks_mode': breaks_mode,
            'colors': colors,
            'no_data_color': _color(cls.get('no_data_color'), '#d9d9d9'),
            # Rampa elegida en el editor (solo para volver a mostrarla al editar)
            'palette': cls.get('palette') if isinstance(cls.get('palette'), str) and IDENT_RE.match(cls.get('palette')) else '',
        },
        'fill_opacity': _number(raw.get('fill_opacity'), 0.75, 0, 1),
        'stroke_color': _color(raw.get('stroke_color'), '#ffffff'),
        'stroke_width': _number(raw.get('stroke_width'), 1, 0, 20),
        'show_labels': bool(raw.get('show_labels', True)),
        'levels': [_level(level, i) for i, level in enumerate(levels)],
    }
    check_cluster(config)
    return config


def is_cluster(level):
    return level.get('type') == LEVEL_CLUSTER


def cluster_level(config):
    '''El nivel de agrupación de puntos (o None).'''
    for level in (config or {}).get('levels') or []:
        if is_cluster(level):
            return level
    return None


def _overlap(a, b):
    a_low, a_high = a.get('min_scale') or 0, a.get('max_scale')
    b_low, b_high = b.get('min_scale') or 0, b.get('max_scale')
    return (a_high is None or b_low < a_high) and (b_high is None or a_low < b_high)


def check_cluster(config):
    '''
    Un único nivel de agrupación y sin solaparse con los de zonas: GeoServer pinta la agrupación
    en todo su rango, no solo donde no hay otro nivel (como el visor con las zonas).
    '''
    clusters = [i for i, level in enumerate(config['levels']) if is_cluster(level)]
    if len(clusters) > 1:
        raise AggregationError(_('There can only be one point clustering level'))
    if not clusters:
        return
    cluster = config['levels'][clusters[0]]
    for i, level in enumerate(config['levels']):
        if i != clusters[0] and _overlap(cluster, level):
            raise AggregationError(_('Level %(a)d: its scales overlap with the point clustering level %(b)d')
                                   % {'a': i + 1, 'b': clusters[0] + 1})


def load(style):
    '''Configuración guardada de un estilo (None si no tiene o no es válida).'''
    if not getattr(style, 'options', None):
        return None
    try:
        return json.loads(style.options)
    except ValueError:
        return None


# Campos de un nivel (y de la configuración) que deciden qué datos se consultan. La clasificación,
# los colores o las escalas no cambian la consulta.
_QUERY_CONFIG_KEYS = ('kind', 'operation', 'value_field')
_QUERY_LEVEL_KEYS = ('type', 'zone_layer_id', 'zone_key', 'point_key', 'spatial_relation', 'label_field',
                     'layer_id', 'value_field')


def _query_signature(config, level_index):
    level = config['levels'][level_index]
    return (tuple(config.get(k) for k in _QUERY_CONFIG_KEYS),
            tuple(level.get(k) for k in _QUERY_LEVEL_KEYS))


def is_saved_level(layer, config, level_index, normalize_fn=None):
    '''
    ¿Consulta este nivel lo mismo que algún nivel de un estilo AG o MS guardado de la capa?

    Las APIs del visor (feature API: area-aggregation/ y multiscale/) reciben la configuración en la
    petición, porque el editor la previsualiza antes de guardarla. A quien no puede gestionar la capa
    (p. ej. un visitante anónimo de un proyecto público) solo se le aceptan los niveles de los estilos
    guardados: así no puede lanzar uniones espaciales con capas y campos arbitrarios.
    '''
    from .models import Style
    normalize_fn = normalize_fn or normalize
    try:
        wanted = _query_signature(config, level_index)
    except (KeyError, IndexError, TypeError):
        return False
    styles = (Style.objects.filter(stylelayer__layer=layer, type__in=('AG', 'MS'))
              .exclude(name__endswith='__tmp'))
    for style in styles:
        try:
            saved = normalize_fn(load(style))
        except Exception:
            continue
        for i in range(len(saved.get('levels') or [])):
            if _query_signature(saved, i) == wanted:
                return True
    return False


def points_max_scale(config):
    '''
    MaxScaleDenominator de las reglas de los puntos: se ven más cerca que cualquier nivel.
    Si algún nivel no tiene límite por abajo, los puntos no se ven nunca (NEVER_SCALE).
    '''
    lows = [level.get('min_scale') for level in config['levels']]
    if any(low is None for low in lows):
        return NEVER_SCALE
    return min(lows)


def level_for_scale(config, scale):
    '''Índice del primer nivel que se ve a esa escala (como el visor), o None.'''
    for i, level in enumerate(config['levels']):
        low, high = level.get('min_scale'), level.get('max_scale')
        if (low is None or scale >= low) and (high is None or scale < high):
            return i
    return None


# --- Colores ----------------------------------------------------------------------------------

def _rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def interpolate_colors(ramp, count):
    '''count colores repartidos a lo largo de la rampa (lista de #rrggbb).'''
    if count <= 1:
        return [ramp[0]]
    out = []
    for i in range(count):
        pos = i * (len(ramp) - 1) / float(count - 1)
        a = int(math.floor(pos))
        b = min(a + 1, len(ramp) - 1)
        t = pos - a
        ca, cb = _rgb(ramp[a]), _rgb(ramp[b])
        out.append('#' + ''.join('%02x' % int(round(x + (y - x) * t)) for x, y in zip(ca, cb)))
    return out


# --- Cortes de clase --------------------------------------------------------------------------

def _clean(values):
    return sorted(float(v) for v in values if v is not None and not (isinstance(v, float) and math.isnan(v)))


def _equal(values, classes):
    low, high = values[0], values[-1]
    step = (high - low) / float(classes)
    return [low + step * i for i in range(classes)] + [high]


def _quantile(values, classes):
    n = len(values)
    breaks = [values[0]]
    for i in range(1, classes):
        # Cuantil por el método del vecino inferior (los cortes son valores reales)
        breaks.append(values[min(n - 1, int(math.floor(i * n / float(classes))))])
    breaks.append(values[-1])
    return breaks


def _jenks(values, classes):
    '''Cortes naturales de Fisher-Jenks (O(n² k); las zonas son pocas, cientos o miles).'''
    n = len(values)
    lower = [[0] * (classes + 1) for _ in range(n + 1)]
    var = [[float('inf')] * (classes + 1) for _ in range(n + 1)]
    for j in range(1, classes + 1):
        lower[1][j] = 1
        var[1][j] = 0.0
    for l in range(2, n + 1):
        s1 = s2 = w = 0.0
        v = 0.0
        for m in range(1, l + 1):
            i3 = l - m + 1
            val = values[i3 - 1]
            s2 += val * val
            s1 += val
            w += 1
            v = s2 - (s1 * s1) / w
            i4 = i3 - 1
            if i4 != 0:
                for j in range(2, classes + 1):
                    if var[l][j] >= v + var[i4][j - 1]:
                        lower[l][j] = i3
                        var[l][j] = v + var[i4][j - 1]
        lower[l][1] = 1
        var[l][1] = v
    breaks = [0.0] * (classes + 1)
    breaks[classes] = values[-1]
    breaks[0] = values[0]
    k = n
    for j in range(classes, 1, -1):
        idx = int(lower[k][j]) - 2
        breaks[j - 1] = values[idx + 1]
        k = int(lower[k][j]) - 1
    return breaks


# Jenks es O(n² k): con más valores se calcula sobre una muestra ordenada (como QGIS). Sin esto,
# p. ej. 14.000 grupos de puntos de Brasil bloqueaban el guardado durante horas.
JENKS_MAX_VALUES = 1000


def _sample(values, size):
    '''Muestra repartida de una lista ordenada (con el mínimo y el máximo).'''
    n = len(values)
    if n <= size:
        return values
    return [values[int(round(i * (n - 1) / float(size - 1)))] for i in range(size)]


def _nice(value):
    '''Redondeo para leyendas: enteros si lo son, si no 4 cifras significativas.'''
    if value == int(value):
        return int(value)
    digits = max(0, 3 - int(math.floor(math.log10(abs(value))))) if value else 0
    return round(value, digits)


def compute_breaks(values, method, classes):
    '''
    classes+1 cortes crecientes: clase i = [breaks[i], breaks[i+1]) y la última cerrada.
    Con pocos valores distintos puede devolver menos clases (cortes repetidos se quitan).
    Sin valores, [].
    '''
    values = _clean(values)
    if not values:
        return []
    if values[0] == values[-1]:
        return [_nice(values[0]), _nice(values[0])]
    distinct = len(set(values))
    classes = max(1, min(classes, distinct))
    if method == 'equal':
        breaks = _equal(values, classes)
    elif method == 'jenks' and classes > 1:
        breaks = _jenks(_sample(values, JENKS_MAX_VALUES), classes)
    else:
        breaks = _quantile(values, classes)
    out = []
    last = len(breaks) - 1
    for i, b in enumerate(breaks):
        b = _nice(b)
        # Un corte repetido se quita, salvo el máximo: si la clase de arriba es un único valor
        # (un municipio muy por encima del resto), se conserva como clase [máx, máx].
        if not out or b > out[-1] or (i == last and len(out) > 1 and out[-1] != out[-2]):
            out.append(b)
    if len(out) == 1:
        out.append(out[0])
    return out


def class_index(value, breaks):
    '''Clase de un valor (como el visor); None sin valor o sin cortes.'''
    if value is None or len(breaks) < 2:
        return None
    last = len(breaks) - 2
    for i in range(last, -1, -1):
        if value >= breaks[i]:
            return i
    return 0


# --- Capas de puntos y de zonas ---------------------------------------------------------------

POINT_TYPES = ('POINT', 'MULTIPOINT')
POLYGON_TYPES = ('POLYGON', 'MULTIPOLYGON')
NUMERIC_TYPES = ('smallint', 'integer', 'bigint', 'numeric', 'real', 'double precision', 'decimal')
VECTOR_LAYER_TYPES = ('v_PostGIS', 'v_PostGIS_View')


def layer_source(layer):
    '''(clave de la base de datos, esquema, tabla) de una capa PostGIS.'''
    params = layer.datastore.get_connection_params_dict()
    db = (str(params.get('host', 'localhost')), str(params.get('port', '5432')), str(params.get('database', '')))
    return db, params.get('schema', 'public'), layer.source_name or layer.name


def table_info(con, schema, table):
    '''
    {'fields': {nombre: tipo}, 'geom': {'column', 'type', 'srid'} o None} de una tabla o vista.
    `con` es un Introspect abierto.
    '''
    fields = {}
    for row in con.get_fields_info(table, schema=schema) or []:
        if isinstance(row, dict):
            name, dtype = row.get('name'), row.get('type')
        else:
            name, dtype = row[1], row[2]
        if name:
            fields[name] = (dtype or '').lower()
    con.cursor.execute(
        'SELECT f_geometry_column, upper(type), srid FROM public.geometry_columns '
        'WHERE f_table_schema = %s AND f_table_name = %s', [schema, table])
    row = con.cursor.fetchone()
    geom = {'column': row[0], 'type': row[1], 'srid': row[2]} if row else None
    if geom:
        fields.pop(geom['column'], None)
    return {'fields': fields, 'geom': geom}


def is_numeric(dtype):
    return any((dtype or '').startswith(t) for t in NUMERIC_TYPES)


class AggregationForbidden(AggregationError):
    '''El usuario no puede leer una de las capas de zonas.'''


def _zone_level(con, db, request, level, index):
    from gvsigol_services.models import Layer
    from gvsigol_services import utils as services_utils
    try:
        zone = Layer.objects.select_related('datastore').get(id=level['zone_layer_id'])
    except Layer.DoesNotExist:
        raise AggregationError(_('Level %d: the zone layer does not exist') % (index + 1))
    if zone.type not in VECTOR_LAYER_TYPES:
        raise AggregationError(_('Level %d: the zone layer must be a PostGIS layer') % (index + 1))
    if request is not None and not services_utils.can_read_layer(request, zone):
        raise AggregationForbidden(_('Level %d: you cannot read the zone layer') % (index + 1))
    zone_db, schema, table = layer_source(zone)
    if zone_db != db:
        raise AggregationError(_('Level %d: the zone layer must be in the same database as the points') % (index + 1))
    info = table_info(con, schema, table)
    if not info['geom'] or info['geom']['type'] not in POLYGON_TYPES:
        raise AggregationError(_('Level %d: the zone layer must be a polygon layer') % (index + 1))
    for name in (level['zone_key'], level.get('label_field')):
        if name and name not in info['fields']:
            raise AggregationError(_('Level %d: the zone layer has no field %s') % (index + 1, name))
    return {'layer': zone, 'schema': schema, 'table': table, 'info': info}


def resolve(request, point_layer, config, levels=None):
    '''
    Comprueba la configuración contra la base de datos y los permisos (request None = sin
    comprobar permisos de las zonas) y devuelve lo que hace falta para consultar:
    {'point': {schema, table, info}, 'levels': {índice: {layer, schema, table, info}}}.
    `levels`: índices a comprobar (por defecto, todos).
    '''
    if point_layer.type not in VECTOR_LAYER_TYPES:
        raise AggregationError(_('The layer must be a PostGIS layer'))
    db, schema, table = layer_source(point_layer)
    con, _params = point_layer.datastore.get_db_connection()
    try:
        info = table_info(con, schema, table)
        if not info['geom'] or info['geom']['type'] not in POINT_TYPES:
            raise AggregationError(_('Area aggregation is only available for point layers'))
        value_field = config.get('value_field')
        if value_field:
            if value_field not in info['fields']:
                raise AggregationError(_('The layer has no field %s') % value_field)
            if not is_numeric(info['fields'][value_field]):
                raise AggregationError(_('The field %s is not numeric') % value_field)
        indexes = range(len(config['levels'])) if levels is None else levels
        resolved = {}
        for i in indexes:
            level = config['levels'][i]
            if is_cluster(level):
                continue
            if level.get('point_key') and level['point_key'] not in info['fields']:
                raise AggregationError(_('Level %d: the layer has no field %s') % (i + 1, level['point_key']))
            resolved[i] = _zone_level(con, db, request, level, i)
        return {'point': {'schema': schema, 'table': table, 'info': info}, 'levels': resolved}
    finally:
        try:
            con.close()
        except Exception:
            pass


# Tamaño del píxel (en unidades del mapa) por unidad de escala: 0,28 mm (OGC, como GeoServer)
OGC_PIXEL = 0.00028


def cluster_scale(level):
    '''Escala representativa de un nivel de agrupación (media geométrica de su rango).'''
    low = level['min_scale']
    high = level.get('max_scale') or low * 4
    return math.sqrt(low * high)


def cluster_breaks(point_layer, config):
    '''
    Cortes del nivel de agrupación de puntos, con el método y las clases de la clasificación, sobre
    los puntos de cada grupo (>= 2) a la escala representativa del nivel: celdas de cell_size
    píxeles en EPSG:3857 (aproxima lo que hace PointStacker). Los guarda en el nivel. Fijos: el
    filtro del visor sí cambia los grupos (GeoServer), pero no las clases.
    '''
    level = cluster_level(config)
    if level is None:
        return config
    cell = level['cell_size'] * cluster_scale(level) * OGC_PIXEL
    db, schema, table = layer_source(point_layer)
    con, _params = point_layer.datastore.get_db_connection()
    values = []
    try:
        info = table_info(con, schema, table)
        if info['geom']:
            from psycopg2 import sql as sqlbuilder
            con.cursor.execute("SET statement_timeout = 30000")
            con.cursor.execute(sqlbuilder.SQL(
                'SELECT count(*) FROM {t} WHERE {g} IS NOT NULL '
                'GROUP BY ST_SnapToGrid(ST_Transform({g}, 3857), %s) HAVING count(*) >= 2'
            ).format(t=sqlbuilder.Identifier(schema, table), g=sqlbuilder.Identifier(info['geom']['column'])), [cell])
            values = [row[0] for row in con.cursor.fetchall()]
    finally:
        try:
            con.close()
        except Exception:
            pass
    cls = config['classification']
    breaks = [int(math.ceil(b)) for b in compute_breaks(values, cls['method'], cls['classes'])] or [2, 2]
    breaks[0] = 2
    level['breaks'] = _breaks(breaks) or [2, 2]
    return config


def cluster_classes(config, level):
    '''
    Clases de un nivel de agrupación: [(desde, hasta o None, color)] con los colores de la
    clasificación (repartidos si salen menos clases).
    '''
    breaks = level.get('breaks') or [2, 2]
    lows = []
    for b in breaks[:-1] or breaks[:1]:
        if not lows or b > lows[-1]:
            lows.append(max(2, b))
    colors = config['classification']['colors']
    if len(lows) != len(colors):
        colors = interpolate_colors(colors, len(lows))
    return [(low, lows[i + 1] if i + 1 < len(lows) else None, colors[i]) for i, low in enumerate(lows)]


def _polygon_tables(con):
    '''{(esquema, tabla)} con alguna columna de polígonos, o None si no se puede consultar.'''
    try:
        con.cursor.execute('SELECT f_table_schema, f_table_name, upper(type) FROM public.geometry_columns')
        return {(row[0], row[1]) for row in con.cursor.fetchall() if row[2] in POLYGON_TYPES}
    except Exception:
        logging.getLogger('gvsigol').exception('Agrupación por áreas: no se pudo leer geometry_columns')
        try:
            con.conn.rollback()   # que las consultas siguientes no vayan sobre una transacción abortada
        except Exception:
            pass
        return None


def zone_candidates(request, point_layer):
    '''Capas de polígonos de la misma base de datos que el usuario puede leer.'''
    from gvsigol_services.models import Layer
    from gvsigol_services import utils as services_utils
    db = layer_source(point_layer)[0]
    candidates = []
    for layer in (Layer.objects.filter(type__in=VECTOR_LAYER_TYPES).select_related('datastore', 'datastore__workspace')
                  .exclude(id=point_layer.id).order_by('title', 'name')):
        try:
            if layer_source(layer)[0] == db:
                candidates.append(layer)
        except Exception:
            continue
    if not candidates:
        return []
    out = []
    con, _params = point_layer.datastore.get_db_connection()
    try:
        # Tablas con alguna geometría de polígonos, en una consulta: las demás capas se descartan sin
        # comprobar permisos ni leer sus campos (antes 3 consultas por cada capa de la instancia)
        polygon_tables = _polygon_tables(con)
        for layer in candidates:
            try:
                if polygon_tables is not None and layer_source(layer)[1:] not in polygon_tables:
                    continue
                if not services_utils.can_read_layer(request, layer):
                    continue
                _db, schema, table = layer_source(layer)
                info = table_info(con, schema, table)
            except Exception:
                continue
            if not info['geom'] or info['geom']['type'] not in POLYGON_TYPES:
                continue
            out.append({
                'id': layer.id, 'name': layer.name, 'title': layer.title or layer.name,
                'workspace': layer.datastore.workspace.name,
                'fields': [{'name': k, 'type': v} for k, v in info['fields'].items()],
            })
    finally:
        try:
            con.close()
        except Exception:
            pass
    return out


# --- Descarga e importación del SLD -----------------------------------------------------------
# Las coropletas no caben en el SLD de la capa de puntos (son polígonos de otras capas y las pinta
# el visor). Para que «Descargar SLD» -> «Importar SLD» recree el estilo, la descarga lleva la
# configuración en un comentario XML (JSON en base64, sin «--») y la importación la reconoce.

SLD_MARKER = 'gvsigol:area-aggregation:v%d' % VERSION
SLD_MARKER_RE = re.compile(r'<!--\s*gvsigol:area-aggregation:v(\d+)\s+([A-Za-z0-9+/=]+)\s*-->')
XML_DECL_RE = re.compile(r'^\s*<\?xml[^>]*\?>')


def embed_in_sld(sld_text, config):
    '''SLD con la configuración de la agrupación en un comentario (tras la declaración XML).'''
    import base64
    if isinstance(sld_text, bytes):
        sld_text = sld_text.decode('utf-8', errors='replace')
    if not config:
        return sld_text
    sld_text = SLD_MARKER_RE.sub('', sld_text)
    payload = base64.b64encode(json.dumps(config, separators=(',', ':')).encode('utf-8')).decode('ascii')
    comment = '<!-- %s %s -->' % (SLD_MARKER, payload)
    match = XML_DECL_RE.match(sld_text)
    if match:
        return sld_text[:match.end()] + '\n' + comment + sld_text[match.end():]
    return comment + '\n' + sld_text


# Referencias a otras capas (exportar / importar proyectos) -----------------------------------
# Los niveles apuntan a capas por id (zonas en AG, otras capas en MS); en otra instalación los ids
# cambian. Al exportar se añade «layer_ref» (workspace:nombre) y al importar se traducen los ids.
# normalize() trabaja con lista blanca: layer_ref no llega a guardarse.
LAYER_REF_KEYS = ('zone_layer_id', 'layer_id')


def layer_references(config):
    '''[(nivel, clave)] de los niveles que apuntan a otra capa por id.'''
    refs = []
    for level in (config or {}).get('levels') or []:
        if not isinstance(level, dict):
            continue
        for key in LAYER_REF_KEYS:
            if level.get(key) not in (None, ''):
                refs.append((level, key))
    return refs


def with_layer_refs(config):
    '''Copia de la configuración con «layer_ref» (workspace:nombre) en cada nivel que apunta a una capa.'''
    if not config:
        return config
    from gvsigol_services.models import Layer
    config = json.loads(json.dumps(config))
    for level, key in layer_references(config):
        try:
            other = Layer.objects.select_related('datastore__workspace').filter(id=int(level[key])).first()
        except (TypeError, ValueError):
            other = None
        if other is not None and other.datastore_id:
            level['layer_ref'] = '%s:%s' % (other.datastore.workspace.name, other.name)
    return config


def remap_layer_ids(config, resolve):
    '''
    Copia con los ids de capa traducidos: resolve(id_original, layer_ref) -> id nuevo o None.
    Lo que no se resuelve queda a 0 (nunca el id original, que aquí puede ser otra capa) y el estilo
    se importará sin esos niveles. Devuelve (config, [referencias no resueltas]).
    '''
    config = json.loads(json.dumps(config or {}))
    missing = []
    for level, key in layer_references(config):
        try:
            old_id = int(level[key])
        except (TypeError, ValueError):
            old_id = None
        new_id = resolve(old_id, level.get('layer_ref'))
        if new_id:
            level[key] = int(new_id)
        else:
            level[key] = 0
            missing.append(level.get('layer_ref') or str(old_id))
    return config, missing


def config_from_sld(sld_text):
    '''Configuración (sin validar) de un SLD descargado de un estilo AG, o None.'''
    import base64
    if isinstance(sld_text, bytes):
        sld_text = sld_text.decode('utf-8', errors='replace')
    match = SLD_MARKER_RE.search(sld_text or '')
    if not match:
        return None
    try:
        config = json.loads(base64.b64decode(match.group(2)).decode('utf-8'))
    except (ValueError, TypeError):
        return None
    return config if isinstance(config, dict) else None


def strip_transformations(sld_text):
    '''
    SLD sin los FeatureTypeStyle con transformación (la agrupación de puntos, que se regenera):
    la importación clásica solo lee el primero y quedarían solo las reglas de la agrupación.
    '''
    from lxml import etree
    raw = sld_text.encode('utf-8') if isinstance(sld_text, str) else sld_text
    try:
        root = etree.fromstring(raw, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError:
        return sld_text
    removed = False
    for fts in root.xpath('//*[local-name()="FeatureTypeStyle"][*[local-name()="Transformation"]]'):
        fts.getparent().remove(fts)
        removed = True
    if not removed:
        return sld_text
    return etree.tostring(root, encoding='utf-8', xml_declaration=True).decode('utf-8')
