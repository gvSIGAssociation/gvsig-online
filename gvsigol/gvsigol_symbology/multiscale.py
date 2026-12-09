# -*- coding: utf-8 -*-
'''
Estilo «Coropletas multiescala» (Style.type = 'MS').

Un estilo de una capa de polígonos (p. ej. municipios) que pinta un mismo fenómeno, ya guardado
en un campo, con un nivel administrativo distinto según la escala: a escalas pequeñas los polígonos
de otra capa (regiones...) con su propio campo y, más cerca, los de la propia capa. No agrega nada:
cada nivel tiene su valor. Las clases se calculan por nivel (con los mismos colores), porque los
valores absolutos de una región y de un municipio no son comparables.

- El nivel de la propia capa (type 'self', uno) lo pinta GeoServer: reglas por clase generadas al
  guardar (services_multiscale), con sus cortes fijos.
- Los niveles de otras capas (type 'layer') los pinta el visor, como las zonas de la agrupación
  por áreas (AG), con la API `multiscale/` de gvsigol_plugin_featureapi.

La configuración va en Style.options (JSON, ver normalize); reutiliza la clasificación y los
colores de area_aggregation.
'''
import json

from django.utils.translation import gettext as _

from . import area_aggregation as ag
from .area_aggregation import AggregationError, AggregationForbidden  # noqa: F401 (las usan las vistas)

VERSION = 1
KIND = 'multiscale'
LEVEL_SELF = 'self'
LEVEL_LAYER = 'layer'
MAX_LEVELS = ag.MAX_LEVELS
NO_DATA_RULE = 'ms_nodata'
CLASS_RULE_PREFIX = 'ms_c'


def _level(raw, index):
    if not isinstance(raw, dict):
        raise AggregationError(_('Invalid level'))
    kind = raw.get('type') or LEVEL_LAYER
    if kind not in (LEVEL_SELF, LEVEL_LAYER):
        raise AggregationError(_('Invalid level'))
    min_scale, max_scale = ag._scales(raw, index)
    level = {
        'type': kind,
        'title': ag._title(raw),
        'value_field': ag._ident(raw.get('value_field'), 'value_field', required=False),
        'label_field': ag._ident(raw.get('label_field'), 'label_field', required=False),
        'min_scale': min_scale,
        'max_scale': max_scale,
    }
    if not level['value_field']:
        raise AggregationError(_('Level %d: choose the field with the value') % (index + 1))
    if kind == LEVEL_LAYER:
        try:
            level['layer_id'] = int(raw.get('layer_id'))
        except (TypeError, ValueError):
            raise AggregationError(_('Level %d: choose the layer') % (index + 1))
    else:
        level['breaks'] = _breaks(raw.get('breaks'))
    return level


def _breaks(raw):
    '''Cortes del nivel de la propia capa (calculados al guardar, ver self_breaks).'''
    if not isinstance(raw, list):
        return []
    out = []
    for v in raw[:ag.MAX_CLASSES + 1]:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return []
        if out and v < out[-1]:
            return []
        out.append(v)
    return out


def normalize(raw):
    '''Configuración del editor -> configuración guardada. Lanza AggregationError.'''
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise AggregationError(_('Invalid configuration'))
    if not isinstance(raw, dict):
        raise AggregationError(_('Invalid configuration'))
    # La clasificación, los colores y el trazo son los de la agrupación por áreas
    base = ag.normalize({
        'classification': raw.get('classification'),
        'fill_opacity': raw.get('fill_opacity'),
        'stroke_color': raw.get('stroke_color'),
        'stroke_width': raw.get('stroke_width'),
        'show_labels': raw.get('show_labels', True),
        'levels': [{'zone_layer_id': 0, 'zone_key': 'x'}],
    })
    levels = raw.get('levels')
    if not isinstance(levels, list) or not levels:
        raise AggregationError(_('Add at least one level'))
    if len(levels) > MAX_LEVELS:
        raise AggregationError(_('Too many levels'))
    config = {
        'version': VERSION,
        'kind': KIND,
        'classification': dict(base['classification'], breaks_mode='fixed'),
        'fill_opacity': base['fill_opacity'],
        'stroke_color': base['stroke_color'],
        'stroke_width': base['stroke_width'],
        'show_labels': base['show_labels'],
        'levels': [_level(level, i) for i, level in enumerate(levels)],
    }
    selfs = [i for i, level in enumerate(config['levels']) if level['type'] == LEVEL_SELF]
    if len(selfs) != 1:
        raise AggregationError(_('There must be exactly one level with the layer of the style'))
    own = config['levels'][selfs[0]]
    for i, level in enumerate(config['levels']):
        if i != selfs[0] and ag._overlap(own, level):
            raise AggregationError(_('Level %(a)d: its scales overlap with the level of the layer of the style (%(b)d)')
                                   % {'a': i + 1, 'b': selfs[0] + 1})
    return config


def load(style):
    return ag.load(style)


def self_level(config):
    for level in (config or {}).get('levels') or []:
        if level.get('type') == LEVEL_SELF:
            return level
    return None


def level_for_scale(config, scale):
    return ag.level_for_scale(config, scale)


# --- Capas --------------------------------------------------------------------------------------

def _layer_info(layer, expected_types=ag.POLYGON_TYPES):
    '''(esquema, tabla, info) de una capa PostGIS de polígonos.'''
    if layer.type not in ag.VECTOR_LAYER_TYPES:
        raise AggregationError(_('The layer must be a PostGIS layer'))
    _db, schema, table = ag.layer_source(layer)
    con, _params = layer.datastore.get_db_connection()
    try:
        info = ag.table_info(con, schema, table)
    finally:
        try:
            con.close()
        except Exception:
            pass
    if not info['geom'] or info['geom']['type'] not in expected_types:
        raise AggregationError(_('The layer must be a polygon layer'))
    return schema, table, info


def _check_fields(info, level, index):
    for name in (level['value_field'], level.get('label_field')):
        if name and name not in info['fields']:
            raise AggregationError(_('Level %d: the layer has no field %s') % (index + 1, name))
    if not ag.is_numeric(info['fields'][level['value_field']]):
        raise AggregationError(_('Level %d: the field %s is not numeric') % (index + 1, level['value_field']))


def resolve(request, layer, config, levels=None):
    '''
    Comprueba la configuración contra la base de datos y los permisos (request None = sin comprobar
    permisos). Devuelve {índice: {'layer', 'schema', 'table', 'info'}} de los niveles pedidos.
    '''
    from gvsigol_services.models import Layer
    from gvsigol_services import utils as services_utils
    indexes = range(len(config['levels'])) if levels is None else levels
    out = {}
    for i in indexes:
        level = config['levels'][i]
        if level['type'] == LEVEL_SELF:
            target = layer
        else:
            try:
                target = Layer.objects.select_related('datastore').get(id=level['layer_id'])
            except Layer.DoesNotExist:
                raise AggregationError(_('Level %d: the layer does not exist') % (i + 1))
            if request is not None and not services_utils.can_read_layer(request, target):
                raise AggregationForbidden(_('Level %d: you cannot read the layer') % (i + 1))
        schema, table, info = _layer_info(target)
        _check_fields(info, level, i)
        out[i] = {'layer': target, 'schema': schema, 'table': table, 'info': info}
    return out


def values(layer, schema, table, field, timeout_ms=30000):
    '''Valores no nulos de un campo (para los cortes).'''
    from psycopg2 import sql as sqlbuilder
    con, _params = layer.datastore.get_db_connection()
    try:
        con.cursor.execute("SET statement_timeout = %s", [timeout_ms])
        con.cursor.execute(sqlbuilder.SQL('SELECT {f} FROM {t} WHERE {f} IS NOT NULL').format(
            f=sqlbuilder.Identifier(field), t=sqlbuilder.Identifier(schema, table)))
        return [row[0] for row in con.cursor.fetchall()]
    finally:
        try:
            con.close()
        except Exception:
            pass


def self_breaks(layer, config):
    '''Cortes fijos del nivel de la propia capa (los usa el SLD de GeoServer). Los guarda en el nivel.'''
    level = self_level(config)
    if level is None:
        return config
    _db, schema, table = ag.layer_source(layer)
    cls = config['classification']
    level['breaks'] = ag.compute_breaks(values(layer, schema, table, level['value_field']),
                                        cls['method'], cls['classes'])
    return config


def classes(config, breaks):
    '''[(desde, hasta o None, color)] de unos cortes, con los colores de la clasificación.'''
    if len(breaks) < 2:
        return []
    # Con menos clases que colores, los primeros colores (como el visor con los otros niveles)
    count = len(breaks) - 1
    colors = config['classification']['colors']
    return [(breaks[i], breaks[i + 1] if i + 1 < count else None, colors[min(i, len(colors) - 1)])
            for i in range(count)]


def candidates(request, layer):
    '''Capas de polígonos (cualquier base de datos PostGIS) que el usuario puede leer, con sus campos.'''
    from gvsigol_services.models import Layer
    from gvsigol_services import utils as services_utils
    out = []
    for other in (Layer.objects.filter(type__in=ag.VECTOR_LAYER_TYPES)
                  .select_related('datastore', 'datastore__workspace').exclude(id=layer.id)
                  .order_by('title', 'name')):
        try:
            if not services_utils.can_read_layer(request, other):
                continue
            _schema, _table, info = _layer_info(other)
        except Exception:
            continue
        out.append(_layer_entry(other, info))
    return out


def _layer_entry(layer, info):
    return {
        'id': layer.id, 'name': layer.name, 'title': layer.title or layer.name,
        'workspace': layer.datastore.workspace.name,
        'fields': [{'name': k, 'type': v, 'numeric': ag.is_numeric(v)} for k, v in info['fields'].items()],
    }


def own_layer(layer):
    '''La propia capa con sus campos (o None si no es de polígonos).'''
    try:
        _schema, _table, info = _layer_info(layer)
    except Exception:
        return None
    return _layer_entry(layer, info)


def extent_3857(layer):
    '''[minx, miny, maxx, maxy] de la capa en EPSG:3857 (para encuadrar la vista previa) o None.'''
    from psycopg2 import sql as sqlbuilder
    try:
        schema, table, info = _layer_info(layer)
        con, _params = layer.datastore.get_db_connection()
        try:
            con.cursor.execute(sqlbuilder.SQL(
                'SELECT ST_XMin(e), ST_YMin(e), ST_XMax(e), ST_YMax(e) FROM '
                '(SELECT ST_Transform(ST_SetSRID(ST_Extent({g})::geometry, {s}), 3857) e FROM {t}) q'
            ).format(g=sqlbuilder.Identifier(info['geom']['column']), s=sqlbuilder.Literal(info['geom']['srid']),
                     t=sqlbuilder.Identifier(schema, table)))
            row = con.cursor.fetchone()
        finally:
            con.close()
        return [float(v) for v in row] if row and row[0] is not None else None
    except Exception:
        return None
