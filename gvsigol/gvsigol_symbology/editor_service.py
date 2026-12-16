# -*- coding: utf-8 -*-
'''
Lógica del editor de simbología del visor (API en editor_api.py).

Es aditiva: no cambia las vistas de la administración. Lee los mismos modelos y devuelve los
mismos datos que las vistas *_update y *_add pasan a sus plantillas, pero en JSON plano (sin
QuerySet ni cadenas preparadas para <script>), para que el visor envíe después el mismo
`style_data` que el editor clásico y el SLD resultante sea idéntico.

Permisos: los mismos que gvsigol_symbology (ver can_edit_style).
'''
import hashlib
import json
import logging
import re as _re

from django.utils.translation import gettext as _

from gvsigol_services import utils as service_utils
from gvsigol_services.models import Layer

from . import area_aggregation, utils
from .models import symbolizers_with_children
from .models import (Style, StyleLayer, Rule, Symbolizer, Library, LibraryRule, ColorRampLibrary,
                     ColorRampFolder, ColorRamp, RasterSymbolizer, ColorMap, ColorMapEntry)

logger = logging.getLogger("gvsigol")

TMP_SUFFIX = '__tmp'

VECTOR_LAYER_TYPES = ('v_PostGIS', 'v_PostGIS_View')

# Tipo de estilo -> módulo de servicios (los mismos que usan las vistas)
SERVICE_MODULES = {
    'US': 'services_unique_symbol',
    'UV': 'services_unique_values',
    'IN': 'services_intervals',
    'EX': 'services_expressions',
    'CP': 'services_clustered_points',
    'CT': 'services_color_table',
    'MC': 'services_map_heat',
    'CS': 'services_custom',
    'AG': 'services_area_aggregation',
}
# Tipos con editor de reglas (style_data JSON) y tipos que se guardan como SLD en texto
RULE_TYPES = ('US', 'UV', 'IN', 'EX', 'CP', 'AG')
SLD_TYPES = ('MC', 'CS')

# get_conf que usa cada vista *_add / *_update (clustered_points usa el de expresiones)
CONF_MODULES = {
    'US': 'services_unique_symbol',
    'UV': 'services_unique_values',
    'IN': 'services_intervals',
    'EX': 'services_expressions',
    'CP': 'services_expressions',
    'CT': 'services_color_table',
    'MC': 'services_map_heat',
    'CS': 'services_custom',
    'AG': 'services_unique_symbol',
}
# Tipos cuya vista añade las bibliotecas de rampas de color
RAMP_TYPES = ('UV', 'IN', 'CT')


class EditorError(Exception):
    '''Error con estado HTTP para la API.'''

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def service_module(style_type, mapping=SERVICE_MODULES):
    import importlib
    return importlib.import_module('gvsigol_symbology.' + mapping[style_type])


# --- Permisos -------------------------------------------------------------------------------------

def _user(request_or_user):
    return getattr(request_or_user, 'user', request_or_user)


def can_edit_style(request_or_user, layer, roles=None):
    '''
    Mismo criterio que las vistas de gvsigol_symbology: usuario autenticado, staff
    (@staff_required) y gestor de la capa (layer_manager_required -> can_manage_layer:
    superusuario, creador de la capa o rol de gestión). Las capas externas no tienen estilos
    propios (tampoco aparecen en style_layer_list).

    roles: roles del usuario ya calculados (p. ej. con request_roles) para no pedirlos otra vez
    por cada capa; si no se pasan se usa can_manage_layer tal cual.
    '''
    user = _user(request_or_user)
    if user is None or not getattr(user, 'is_authenticated', False) or not getattr(user, 'is_staff', False):
        return False
    if not isinstance(layer, Layer):
        layer = Layer.objects.filter(id=layer).first()
        if layer is None:
            return False
    if layer.external:
        return False
    if roles is None:
        return bool(service_utils.can_manage_layer(request_or_user, layer))
    # Lo mismo que can_manage_layer, con los roles ya resueltos
    if user.is_superuser or layer.created_by == user.username:
        return True
    return layer.layermanagerole_set.filter(role__in=list(roles)).exists()


def request_roles(request):
    '''Roles del usuario, calculados una vez por petición (con Keycloak puede ser una llamada remota).'''
    cached = getattr(request, '_symbology_editor_roles', None)
    if cached is None:
        from gvsigol_auth import auth_backend
        try:
            cached = list(auth_backend.get_roles(request) or [])
        except Exception:
            logger.exception('Error obteniendo los roles del usuario')
            cached = []
        try:
            setattr(request, '_symbology_editor_roles', cached)
        except Exception:
            pass
    return cached


def can_edit_style_cached(request, layer):
    '''can_edit_style para muchas capas en la misma petición (configuración del proyecto).'''
    user = _user(request)
    if user is None or not getattr(user, 'is_authenticated', False) or not getattr(user, 'is_staff', False):
        return False  # sin pedir roles
    if getattr(layer, 'external', False):
        return False
    if user.is_superuser or layer.created_by == user.username:
        return True
    return can_edit_style(request, layer, roles=request_roles(request))


def can_use_libraries(request_or_user):
    '''Bibliotecas de símbolos y rampas: staff, como sus vistas (solo lectura desde el visor).'''
    user = _user(request_or_user)
    return bool(user is not None and getattr(user, 'is_authenticated', False) and getattr(user, 'is_staff', False))


def get_editable_layer(request, layer_id):
    try:
        layer_id = int(layer_id)
    except (TypeError, ValueError):
        raise EditorError('Not found', 404)
    layer = Layer.objects.filter(id=layer_id).select_related('datastore__workspace__server').first()
    if layer is None:
        raise EditorError('Not found', 404)
    if not can_edit_style(request, layer):
        raise EditorError('Not allowed', 403)
    return layer


def get_layer_style(layer, style_id):
    '''El estilo debe pertenecer a la capa (como layer_manager_required). Los __tmp no se exponen.'''
    try:
        style_id = int(style_id)
    except (TypeError, ValueError):
        raise EditorError('Not found', 404)
    link = StyleLayer.objects.filter(layer=layer, style_id=style_id).select_related('style').first()
    if link is None or link.style.name.endswith(TMP_SUFFIX):
        raise EditorError('Not found', 404)
    return link.style


# --- Capa y tipos de estilo -----------------------------------------------------------------------

IS_POINTS_TTL = 300


def _is_points(layer):
    '''
    Igual que select_legend_type: mira las columnas geométricas en la BD. Con la conexión real de la
    capa (get_db_connection: nuevo modelo de conexiones y tabla source_name); antes se leía
    connection_params a mano con layer.name y en esas capas no se ofrecían CP ni AG.
    '''
    from django.core.cache import cache
    layer_id = getattr(layer, 'id', None)
    key = 'symbology:is_points:%s' % layer_id
    if layer_id is not None:
        try:
            cached = cache.get(key)
        except Exception:
            cached = None
        if cached is not None:
            return cached
    result = _points_info(layer)
    if result is None:
        return False
    if layer_id is not None:
        # allowed_types lo pide en cada recarga de la lista, editor-conf, alta y vista previa de un
        # estilo nuevo (una cada 500 ms al editar), y cada vez abría una conexión a la BD de la capa.
        # 5 minutos por capa; los fallos no se guardan.
        try:
            cache.set(key, result, IS_POINTS_TTL)
        except Exception:
            pass
    return result


def _points_info(layer):
    '''True / False si la capa es (o no) de puntos; None si no se ha podido consultar.'''
    try:
        i, source_name, schema = layer.get_db_connection()
        with i as c:
            rows = c.get_geometry_columns_info(source_name, schema)
        return any(r[5] in ('MULTIPOINT', 'POINT') for r in rows)
    except Exception:
        logger.exception('Error obteniendo las columnas geométricas de la capa %s', layer.name)
        return None


def allowed_types(layer):
    '''Tipos que ofrece select_legend_type para la capa (mismo orden).'''
    if layer.type in VECTOR_LAYER_TYPES:
        types = ['US', 'UV', 'IN', 'EX', 'MC', 'CS']
        if _is_points(layer):
            types.append('CP')
            types.append('AG')
        return types
    return ['CT', 'CS']


def layer_summary(layer):
    ws = layer.datastore.workspace
    return {
        'id': layer.id,
        'name': layer.name,
        'title': layer.title,
        'type': layer.type,
        'workspace': ws.name,
        'qualified_name': ws.name + ':' + layer.name,
        'is_vector': layer.type in VECTOR_LAYER_TYPES,
        'cached': bool(getattr(layer, 'cached', False)),
    }


def _scale(value):
    '''Como las vistas: una escala solo se muestra si es >= 0.'''
    try:
        return int(value) if value is not None and int(value) >= 0 else None
    except (TypeError, ValueError):
        return None


def style_summary(style):
    data = {
        'id': style.id,
        'name': style.name,
        'title': style.title,
        'type': style.type,
        'is_default': style.is_default,
        'minscale': _scale(style.minscale),
        'maxscale': _scale(style.maxscale),
        'has_custom_legend': style.has_custom_legend,
        'editable': style.type in SERVICE_MODULES,
    }
    if style.type == 'AG':
        # El visor la necesita para pintar las coropletas al refrescar la capa tras guardar
        data['aggregation'] = area_aggregation.load(style)
    return data


def list_styles(layer):
    links = (StyleLayer.objects.filter(layer=layer).select_related('style')
             .exclude(style__name__endswith=TMP_SUFFIX).order_by('style__order', 'style_id'))
    return [style_summary(link.style) for link in links]


# --- Detalle de un estilo (lo mismo que las vistas *_update) --------------------------------------

def plain_symbolizer(sym):
    '''
    symbolizer_to_json da {type, order, json: serialización de Django con pk}. El visor recibe
    los campos planos y las opciones (tramas, etiquetas...) ya como objeto; al guardar se
    vuelven a enviar como los manda el editor clásico (ver symbolizer_factory).
    '''
    out = {'type': sym.get('type'), 'order': sym.get('order')}
    try:
        fields = json.loads(sym.get('json') or '[]')[0].get('fields', {})
    except (TypeError, ValueError, IndexError, AttributeError):
        fields = {}
    for key, value in fields.items():
        if key == 'options' and isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        out[key] = value
    return out


def _rule_to_dict(rule):
    '''Lo mismo que views._rule_to_dict, con los simbolizadores en formato plano.'''
    from .views import _rule_to_dict as view_rule_to_dict
    data = view_rule_to_dict(rule)
    if data.get('filter'):
        try:
            data['filter'] = json.loads(data['filter'])
        except (TypeError, ValueError):
            pass
    else:
        data['filter'] = ''
    data['symbolizers'] = [plain_symbolizer(s) for s in data['symbolizers']]
    return data


def _property_name(rules, style_type):
    '''Campo de clasificación, con la misma lógica que unique_*_update e intervals_update.'''
    name = None
    for r in rules:
        if not (r and r['filter']):
            continue
        flt = r['filter']
        if isinstance(flt, str):
            try:
                flt = json.loads(flt)
            except (TypeError, ValueError):
                continue
        if style_type == 'IN':
            if isinstance(flt, list):
                name = flt[0].get('field') if flt and isinstance(flt[0], dict) else name
            elif isinstance(flt, dict):
                name = flt.get('field')
        elif isinstance(flt, dict):
            if 'field' in flt:
                name = flt.get('field')
            if 'property_name' in flt:
                name = flt.get('property_name')
    return name


def _color_table_rule(style):
    r = Rule.objects.get(style=style)
    rs = RasterSymbolizer.objects.get(rule=r)
    cm = ColorMap.objects.get(id=rs.color_map.id)
    # Objetos planos (el editor clásico recibe la serialización de Django, con pk e ids internos)
    entries = [{'order': e.order, 'color': e.color, 'quantity': e.quantity, 'label': e.label, 'opacity': e.opacity}
               for e in ColorMapEntry.objects.filter(color_map=cm).order_by('order', 'id')]
    return {
        'id': r.id, 'name': r.name, 'title': r.title, 'abstract': '', 'filter': '',
        'minscale': r.minscale, 'maxscale': r.maxscale, 'order': r.order, 'entries': entries,
        'color_map': {'type': cm.type, 'extended': cm.extended},
    }


def style_detail(style):
    data = style_summary(style)
    if style.type in RULE_TYPES:
        # Las vistas solo ordenan los puntos agrupados; aquí siempre, para que el orden sea estable
        qs = Rule.objects.filter(style=style).order_by('order', 'id')
        rules = [_rule_to_dict(r) for r in qs]
        data['rules'] = rules
        if style.type in ('US', 'UV', 'IN'):
            data['property_name'] = _property_name(rules, style.type)
        if style.type == 'IN':
            data['intervals'] = len([r for r in rules if not r['name'].endswith('_text')])
    elif style.type == 'CT':
        data['rule'] = _color_table_rule(style)
        data['custom_legend_url'] = style.custom_legend_url
    elif style.type in SLD_TYPES:
        data['sld'] = style.sld
    data['fingerprint'] = fingerprint(data)
    return data


def fingerprint(detail):
    '''Huella del contenido guardado: el visor la devuelve al guardar para no pisar cambios ajenos.'''
    payload = {k: v for k, v in detail.items() if k != 'fingerprint'}
    text = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:32]


# --- Configuración del editor (lo mismo que get_conf, en JSON plano) ------------------------------

def _plain(value):
    '''Deshace json_for_script (cadena JSON para <script>) y descarta lo no serializable.'''
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def editor_conf(request, layer, style_type):
    if style_type not in CONF_MODULES:
        raise EditorError(_('Unknown style type'), 400)
    if style_type not in allowed_types(layer):
        raise EditorError(_('Style type not allowed for this layer'), 400)
    conf = service_module(style_type, CONF_MODULES).get_conf(request, layer.id)
    out = {
        'type': style_type,
        'layer': layer_summary(layer),
        'style_name': conf.get('style_name'),
    }
    if 'featureType' in conf:
        out['feature_type'] = conf['featureType']
    if 'fonts' in conf:
        out['fonts'] = list(conf['fonts'].keys()) if isinstance(conf['fonts'], dict) else conf['fonts']
    if 'json_alphanumeric_fields' in conf:
        out['fields'] = _plain(conf['json_alphanumeric_fields'])
    if 'json_numeric_fields' in conf:
        out['numeric_fields'] = _plain(conf['json_numeric_fields'])
    elif 'numeric_fields' in conf:
        out['numeric_fields'] = conf['numeric_fields']
    if 'extent' in conf:
        out['extent'] = _plain(conf['extent'])
        out['extent_epsg'] = conf.get('extent_epsg')
    if style_type in RAMP_TYPES or style_type == 'MC':
        out['ramp_libraries'] = list_ramp_libraries()
    if style_type == 'MC':
        out['geometry_field'] = geometry_field(layer)
    if style_type in AI_STYLE_TYPES:
        out['ai_style'] = ai_style(request, layer)
    if style_type in RULE_TYPES:
        out['libraries'] = list_libraries()
    if style_type == 'AG':
        out.update(_aggregation_conf(layer))
    return out


def _aggregation_conf(layer):
    '''Campos de la capa de puntos (todos y los numéricos) y rampas, para el editor de AG.'''
    out = {'ramp_libraries': list_ramp_libraries()}
    try:
        _db, schema, table = area_aggregation.layer_source(layer)
        con, _params = layer.datastore.get_db_connection()
        try:
            info = area_aggregation.table_info(con, schema, table)
        finally:
            con.close()
        out['point_fields'] = [{'name': k, 'type': v} for k, v in info['fields'].items()]
        out['numeric_fields'] = [k for k, v in info['fields'].items() if area_aggregation.is_numeric(v)]
    except Exception:
        logger.exception('Error leyendo los campos de la capa %s', layer.name)
        out['point_fields'] = []
        out['numeric_fields'] = []
    return out


# --- Asistente de IA (lo aporta un plugin, p. ej. GeoAgents; sin él, no hay) -----------------------

# Tipos que sabe proponer el asistente «Sugerir estilo con IA» (unique_symbol, unique_values, intervals)
AI_STYLE_TYPES = ('US', 'UV', 'IN')


def ai_style(request, layer):
    '''{'url': ...} del asistente de estilos si está disponible para el usuario y la capa, o None.
    Criterio: gvsigol_core.ai_assist. Solo lo usa el editor del visor (la administración ya no lo ofrece).'''
    try:
        from gvsigol_core import ai_assist
    except ImportError:
        return None
    conf = ai_assist.get(ai_assist.STYLE_SUGGESTION, request, layer)
    if not conf:
        return None
    out = {'url': conf['url']}
    # Asistente conversacional (v2), si el plugin lo ofrece; 'url' es el de «Sugerir con IA» de una sola respuesta
    if isinstance(conf.get('assistant_url'), str) and conf['assistant_url']:
        out['assistant_url'] = conf['assistant_url']
        # Ruta de los trabajos en segundo plano tal como la da el plugin (antes el visor la reconstruía)
        if isinstance(conf.get('assistant_jobs_url'), str) and conf['assistant_jobs_url']:
            out['assistant_jobs_url'] = conf['assistant_jobs_url']
    return out


# --- Bibliotecas de símbolos y rampas (solo lectura) ----------------------------------------------

def list_libraries():
    return [{'id': lib.id, 'name': lib.name, 'description': lib.description}
            for lib in Library.objects.all().order_by('name', 'id')]


def library_symbols(library_id):
    '''Lo mismo que get_symbols_from_library.'''
    rules = []
    for lr in LibraryRule.objects.filter(library_id=int(library_id)).select_related('rule'):
        r = lr.rule
        rules.append({
            'id': r.id, 'name': r.name, 'title': r.title, 'abstract': '', 'filter': '',
            'minscale': -1, 'maxscale': -1, 'order': 0,
            'symbolizers': [plain_symbolizer(utils.symbolizer_to_json(s))
                            for s in symbolizers_with_children(Symbolizer.objects.filter(rule=r).order_by('order'))],
        })
    return rules


def list_ramp_libraries():
    return [{'id': lib.id, 'name': lib.name} for lib in ColorRampLibrary.objects.all().order_by('name', 'id')]


def ramp_library_tree(library_id):
    '''Carpetas y rampas de una biblioteca (get_folders_from_library + get_ramps_from_folder).'''
    folders = []
    for folder in ColorRampFolder.objects.filter(color_ramp_library_id=int(library_id)).order_by('name', 'id'):
        ramps = []
        for ramp in ColorRamp.objects.filter(color_ramp_folder_id=folder.id).order_by('name', 'id'):
            try:
                definition = json.loads(ramp.definition)
            except (TypeError, ValueError):
                continue
            ramps.append({'id': ramp.id, 'name': ramp.name, 'definition': definition})
        folders.append({'id': folder.id, 'name': folder.name, 'color_ramps': ramps})
    return folders


# --- Datos de la capa para clasificar -------------------------------------------------------------

def unique_values(layer, field):
    '''{values, truncated, limit}: los primeros UNIQUE_VALUES_LIMIT valores distintos del campo.'''
    if not field:
        raise EditorError(_('Missing field'), 400)
    if layer.type not in VECTOR_LAYER_TYPES:
        raise EditorError(_('Not a vector layer'), 400)
    i, source_name, schema = layer.get_db_connection()
    with i as c:
        return utils.limited_unique_values(c, schema, source_name, field)


def minmax_values(layer, field):
    '''Como get_minmax_values: {min, max} o None (tabla real de la capa, ver utils.layer_field_minmax).'''
    if not field:
        raise EditorError(_('Missing field'), 400)
    if layer.type not in VECTOR_LAYER_TYPES:
        raise EditorError(_('Not a vector layer'), 400)
    return utils.layer_field_minmax(layer, field)


# --- Escritura (F2) -------------------------------------------------------------------------------
#
# El visor envía el mismo formato plano que recibe en style_detail. Aquí se convierte al
# `style_data` que manda el editor clásico y se llama a los mismos services_<tipo>, así que el
# SLD y las filas guardadas son las mismas que si se hubiera guardado desde la administración.

STYLE_NAME_RE = _re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]*$')
SYMBOLIZER_TYPES = ('PolygonSymbolizer', 'LineSymbolizer', 'MarkSymbolizer', 'ExternalGraphicSymbolizer',
                    'TextSymbolizer')


def geoserver_for(layer):
    from gvsigol_services import geographic_servers
    return geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)


def _scale_in(value):
    '''Como el editor clásico: vacío o negativo -> -1.'''
    if value in (None, ''):
        return -1
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise EditorError(_('Invalid scale'), 400)
    if value < 0:
        return -1
    return int(value) if value == int(value) else value


def _filter_in(value):
    '''
    Los servicios esperan '' (sin filtro) o el filtro como objeto o lista (lo serializan ellos),
    también en la regla de la etiqueta (TextSymbolizer.filterCode = lista de expresiones).
    '''
    if value in (None, ''):
        return ''
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise EditorError(_('Invalid filter'), 400)
    if not isinstance(value, (dict, list)):
        raise EditorError(_('Invalid filter'), 400)
    return value


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _rule_in(rule):
    if not isinstance(rule, dict) or not rule.get('name'):
        raise EditorError(_('Invalid rule'), 400)
    return {
        'name': str(rule.get('name')),
        'title': rule.get('title') if rule.get('title') is not None else str(rule.get('name')),
        'abstract': '',
        'filter': _filter_in(rule.get('filter')),
        'minscale': _scale_in(rule.get('minscale')),
        'maxscale': _scale_in(rule.get('maxscale')),
        'order': _int(rule.get('order')),
    }


def _symbolizer_in(sym):
    '''Formato plano -> {'type', 'order', 'json': texto}, como Symbolizer.toJSON del editor clásico.'''
    if not isinstance(sym, dict) or sym.get('type') not in SYMBOLIZER_TYPES:
        raise EditorError(_('Invalid symbolizer'), 400)
    fields = {k: v for k, v in sym.items() if k not in ('type', 'order', 'id')}
    if fields.get('options') in ('', None):
        fields.pop('options', None)
    return {'type': sym['type'], 'order': _int(sym.get('order')), 'json': json.dumps(fields)}


def to_style_data(style_type, payload, name):
    '''Payload del visor -> style_data del editor clásico (tipos con reglas y tabla de color).'''
    data = {
        'name': name,
        'title': payload.get('title') or '',
        'is_default': bool(payload.get('is_default')),
        'minscale': _scale_in(payload.get('minscale')),
        'maxscale': _scale_in(payload.get('maxscale')),
    }
    if style_type == 'CT':
        # Se aceptan como en style_detail (dentro de «rule») o al nivel del estilo
        entries = payload.get('entries')
        if entries is None and isinstance(payload.get('rule'), dict):
            entries = payload['rule'].get('entries')
        if not isinstance(entries, list) or not entries:
            raise EditorError(_('The color table needs at least one entry'), 400)
        rule = payload.get('rule') or {'name': name, 'title': data['title']}
        data['rule'] = _rule_in(rule)
        clean = []
        for i, entry in enumerate(entries):
            if not isinstance(entry, dict) or entry.get('quantity') in (None, ''):
                raise EditorError(_('Invalid color table entry'), 400)
            clean.append({'json': json.dumps({
                'order': _int(entry.get('order'), i), 'color': entry.get('color') or '#000000',
                'quantity': entry.get('quantity'), 'label': entry.get('label') or '',
                'opacity': entry.get('opacity') if entry.get('opacity') is not None else 1})})
        data['entries'] = clean
        return data
    rules = payload.get('rules')
    if not isinstance(rules, list) or not rules:
        raise EditorError(_('The style needs at least one rule'), 400)
    out = []
    for rule in rules:
        symbolizers = rule.get('symbolizers') if isinstance(rule, dict) else None
        if not isinstance(symbolizers, list):
            raise EditorError(_('Invalid rule'), 400)
        out.append({'rule': _rule_in(rule),
                    'symbolizers': sorted((_symbolizer_in(s) for s in symbolizers), key=lambda s: s['order'])})
    data['rules'] = out
    return data


def _new_style_name(layer, requested):
    if requested:
        name = str(requested).strip()
        if len(name) > 100 - len(TMP_SUFFIX) or not STYLE_NAME_RE.match(name) or name.endswith(TMP_SUFFIX):
            raise EditorError(_('Invalid style name'), 400)
    else:
        ws = layer.datastore.workspace
        name = ws.name + '_' + layer.name + '_' + str(utils.get_next_index(layer))
    return name


def _check_fingerprint(style, payload):
    current = style_detail(style)
    sent = payload.get('fingerprint')
    if not sent:
        raise EditorError(_('Missing fingerprint'), 400)
    if sent != current['fingerprint']:
        raise EditorConflict(current)


class EditorConflict(EditorError):
    '''El estilo cambió desde que el visor lo leyó (409). Lleva el estado actual.'''

    def __init__(self, current):
        super().__init__(_('The style has been changed by someone else. Reload it before saving.'), 409)
        self.current = current


def _style_error():
    message = utils.get_style_error() or _('Error creating style')
    utils.clear_style_error()
    return EditorError(message, 400)


def _call_service(request, style_type, payload, layer, gs, name, style=None, is_preview=False):
    '''Llama a services_<tipo>.create_style / update_style como lo hacen las vistas.'''
    module = service_module(style_type)
    utils.clear_style_error()
    title = payload.get('title') or ''
    if style_type in SLD_TYPES:
        sld = payload.get('sld')
        if not isinstance(sld, str) or not sld.strip():
            raise EditorError(_('The SLD is empty'), 400)
        is_default = bool(payload.get('is_default'))
        if style is None:
            return module.create_style(name, title, is_default, sld, layer, gs, is_preview)
        return module.update_style(title, is_default, sld, layer, gs, style, is_preview)
    data = to_style_data(style_type, payload, name)
    if style_type == 'CT':
        # La vista previa no usa la leyenda (va por JSON, sin fichero): antes cada cambio de una
        # tabla nueva con «Leyenda propia» daba «Select the legend image»
        legend = 'true' if payload.get('has_custom_legend') and not is_preview else 'false'
        if legend == 'true' and style is None and 'file' not in request.FILES:
            raise EditorError(_('Select the legend image'), 400)
        if style is None:
            return module.create_style(request, data, layer, gs, is_preview, legend)
        return module.update_style(request, data, layer, gs, style, is_preview, legend)
    if style_type == 'AG':
        # La vista previa solo enseña los puntos (las coropletas no se previsualizan), a todas las
        # escalas y sin exigir una configuración completa mientras se edita.
        config = None if is_preview else aggregation_in(request, layer, payload.get('aggregation'))
        if style is None:
            return module.create_style(request, data, layer, gs, is_preview, config=config)
        return module.update_style(request, data, layer, gs, style, is_preview, config=config)
    if style is None:
        return module.create_style(request, data, layer, gs, is_preview)
    return module.update_style(request, data, layer, gs, style, is_preview)


def aggregation_in(request, layer, raw):
    '''Configuración de la agrupación por áreas, validada contra la BD y los permisos.'''
    try:
        config = area_aggregation.normalize(raw)
        area_aggregation.resolve(request, layer, config)
        area_aggregation.cluster_breaks(layer, config)
    except area_aggregation.AggregationForbidden as exc:
        raise EditorError(str(exc), 403)
    except area_aggregation.AggregationError as exc:
        raise EditorError(str(exc), 400)
    return config


def aggregation_zones(request, layer):
    return area_aggregation.zone_candidates(request, layer)


def _after_save(layer, gs, style, preview_name, request=None):
    '''
    Lo mismo que views._style_saved_response, sin la respuesta HTTP. Borra la vista previa de
    siempre («<nombre>__tmp») y, con request, la propia de quien guarda (ver user_preview_base).
    '''
    from .views import delete_preview_style
    delete_preview_style(None, preview_name, gs, layer=layer)
    if request is not None:
        own = user_preview_base(request, preview_name)
        if own != preview_name:
            delete_preview_style(None, own, gs, layer=layer)
    gs.reload_nodes()
    if style.is_default:
        try:
            gs.updateThumbnail(layer)
        except Exception:
            logger.exception('Error regenerando la miniatura de la capa %s', layer.name)
        if getattr(layer, 'cached', False):
            try:
                from gvsigol_services.tasks import do_layer_cache_clear
                do_layer_cache_clear(layer, gs)
            except Exception:
                logger.exception('Error vaciando la caché de la capa %s', layer.name)


def create_style(request, layer, payload):
    style_type = str(payload.get('type') or '').upper()
    if style_type not in allowed_types(layer):
        raise EditorError(_('Style type not allowed for this layer'), 400)
    name = _new_style_name(layer, payload.get('name'))
    if Style.objects.filter(name=name).exists():
        raise EditorError(_('There is already a style named') + ' ' + name, 400)
    gs = geoserver_for(layer)
    try:
        style = _call_service(request, style_type, payload, layer, gs, name)
    except EditorError:
        raise
    except Exception as exc:
        logger.exception('Editor de simbología: error creando el estilo %s', name)
        raise EditorError(str(exc) or _('Error creating style'), 400)
    if not style:
        raise _style_error()
    _after_save(layer, gs, style, name, request=request)
    return style_detail(style)


def update_style(request, layer, style, payload):
    if style.type not in SERVICE_MODULES:
        raise EditorError(_('This style type cannot be edited'), 400)
    sent_type = payload.get('type')
    if sent_type and str(sent_type).upper() != style.type:
        raise EditorError(_('The style type cannot be changed'), 400)
    _check_fingerprint(style, payload)
    payload = dict(payload)
    if style.is_default:
        # Quitar la marca dejaría la capa sin estilo predeterminado: se cambia eligiendo otro.
        payload['is_default'] = True
    gs = geoserver_for(layer)
    try:
        saved = _call_service(request, style.type, payload, layer, gs, style.name, style=style)
    except EditorError:
        raise
    except Exception as exc:
        logger.exception('Editor de simbología: error actualizando el estilo %s', style.name)
        raise EditorError(str(exc) or _('Error creating style'), 400)
    if not saved:
        raise _style_error()
    _after_save(layer, gs, saved, style.name, request=request)
    return style_detail(Style.objects.get(id=saved.id))


def delete_style(layer, style, payload):
    '''Mismas reglas que style_layer_delete: no el predeterminado ni el último estilo.'''
    _check_fingerprint(style, payload)
    real = StyleLayer.objects.filter(layer=layer).exclude(style__name__endswith=TMP_SUFFIX).count()
    if real <= 1:
        raise EditorError(_('The layer must contain at least one style'), 400)
    if style.is_default:
        raise EditorError(_('Can not delete a default style'), 400)
    gs = geoserver_for(layer)
    from . import services
    services.delete_style(style.id, gs)
    # Sus vistas previas («<nombre>__tmp» y las de cada usuario «<nombre>__u<id>__tmp»), si quedaron
    preview_re = r'^%s(__u[0-9]+)?%s$' % (_re.escape(style.name), _re.escape(TMP_SUFFIX))
    for link in StyleLayer.objects.filter(layer=layer, style__name__regex=preview_re).select_related('style'):
        try:
            services.delete_style(link.style.id, gs)
        except Exception:
            logger.exception('Error borrando la vista previa %s', link.style.name)
    gs.reload_nodes()


def set_default(layer, style):
    '''Marca el estilo como predeterminado (en gvSIG y en GeoServer) sin regenerar su SLD.'''
    from django.db import transaction
    if style.is_default:
        return style_detail(style)
    gs = geoserver_for(layer)
    with transaction.atomic():
        utils.set_not_default_styles(layer)
        style.is_default = True
        style.save(update_fields=['is_default'])
        if not gs.setLayerStyle(layer, style.name, True):
            raise EditorError(_('GeoServer could not set the default style'), 502)
    _after_save(layer, gs, style, style.name)
    return style_detail(style)


# --- Vista previa con estilo temporal «<nombre>__tmp» (como update_preview) -----------------------

USER_PREVIEW_MARK = '__u'


def user_preview_base(request, base):
    '''
    Base del temporal de vista previa de quien edita: «<nombre>__u<id>» (temporal «<nombre>__u<id>__tmp»).
    Antes era «<nombre>__tmp» para todos: dos personas con el mismo estilo se pisaban la vista previa
    y guardar o cancelar le borraba la suya a la otra. Sin usuario, o si el nombre no cabe en los 100
    caracteres del modelo, la de siempre.
    '''
    user = getattr(request, 'user', None)
    user_id = getattr(user, 'id', None) if user is not None and getattr(user, 'is_authenticated', False) else None
    if not user_id:
        return base
    own = '%s%s%d' % (base, USER_PREVIEW_MARK, user_id)
    if len(own) + len(TMP_SUFFIX) > 100:
        return base
    return own


def _preview_base(layer, payload):
    style_id = payload.get('style_id')
    if style_id:
        return get_layer_style(layer, style_id)
    return None


def save_preview(request, layer, payload):
    '''
    Crea o actualiza el estilo temporal y devuelve su nombre e id: el visor lo aplica a la capa
    (WMS: STYLES=<nombre>; teselas vectoriales: mapbox-style/<id>/) y lo borra al terminar.
    '''
    base_style = _preview_base(layer, payload)
    style_type = base_style.type if base_style else str(payload.get('type') or '').upper()
    if base_style is None and style_type not in allowed_types(layer):
        raise EditorError(_('Style type not allowed for this layer'), 400)
    if style_type not in SERVICE_MODULES:
        raise EditorError(_('This style type cannot be edited'), 400)
    base = base_style.name if base_style else _new_style_name(layer, payload.get('name'))
    own_base = user_preview_base(request, base)
    tmp_name = own_base + TMP_SUFFIX
    payload = dict(payload, is_default=False)
    existing = (StyleLayer.objects.filter(layer=layer, style__name=tmp_name).select_related('style').first())
    if existing is None and Style.objects.filter(name=tmp_name).exists():
        raise EditorError(_('There is already a style named') + ' ' + tmp_name, 400)
    gs = geoserver_for(layer)
    try:
        style = _call_service(request, style_type, payload, layer, gs, own_base,
                              style=existing.style if existing else None, is_preview=True)
    except EditorError:
        raise
    except Exception as exc:
        logger.exception('Editor de simbología: error en la vista previa %s', tmp_name)
        raise EditorError(str(exc) or _('Error creating style'), 400)
    if not style:
        raise _style_error()
    gs.reload_nodes()
    result = {'style_name': style.name, 'style_id': style.id, 'base_name': base}
    vector_tile = preview_vector_tile_style(layer, style, payload.get('source_layer'))
    if vector_tile is not None:
        result['vector_tile'] = vector_tile
    return result


def preview_vector_tile_style(layer, style, source_layer=None):
    '''
    Estilo Mapbox de la vista previa para capas de teselas vectoriales, preparado igual que en
    la lista de la capa (get_all_styles_for_layer): normalizado y con el source-layer del visor.
    El endpoint mapbox-style/<id>/ lo devuelve sin preparar. None si no aplica o falla.
    '''
    if not getattr(layer, 'vector_tile', False):
        return None
    try:
        from gvsigol_plugin_featureapi import mapbox_style_converter as mc
    except ImportError:
        return None
    try:
        mapbox_style = mc.convert_style_to_mapbox(layer_id=layer.id, style_obj=style, layer_obj=layer)
        mapbox_style = mc.normalize_mapbox_style(mapbox_style, style_id=style.id)
        mapbox_style = mc.prepare_mapbox_style_for_openlayers(mapbox_style, str(source_layer or layer.name))
        return {
            'style_id': style.id,
            'style_name': style.name,
            'style_title': style.title or style.name,
            'default': False,
            'style_type': style.type,
            'mapbox_style': mapbox_style,
            'icons': mc.collect_external_graphic_icons(layer),
        }
    except Exception:
        logger.exception('Editor de simbología: no se pudo convertir la vista previa %s a Mapbox', style.name)
        return None


def delete_preview(layer, base_name, request=None):
    '''Borra el estilo temporal de quien edita en esta capa (solo los «__tmp» enlazados a ella).'''
    if not base_name or not STYLE_NAME_RE.match(str(base_name)):
        raise EditorError(_('Invalid style name'), 400)
    tmp_name = user_preview_base(request, str(base_name)) + TMP_SUFFIX
    links = StyleLayer.objects.filter(layer=layer, style__name=tmp_name).select_related('style')
    if not links:
        return False
    gs = geoserver_for(layer)
    from . import services
    for link in links:
        try:
            services.delete_style(link.style.id, gs)
        except Exception:
            logger.exception('Error borrando la vista previa %s', tmp_name)
    gs.reload_nodes()
    return True


# --- F7: datos ráster, importar y descargar SLD ---------------------------------------------------

def raster_stats(layer):
    '''Estadísticas por banda {min, max, mean, stdev} (como get_raster_statistics) o None.'''
    if layer.type in VECTOR_LAYER_TYPES:
        raise EditorError(_('Not a raster layer'), 400)
    try:
        params = json.loads(layer.datastore.connection_params)
    except (TypeError, ValueError):
        return None
    if 'url' not in params:
        return None
    try:
        bands = utils.get_raster_stats(params['url'])
    except Exception:
        logger.exception('Error leyendo las estadísticas del ráster de la capa %s', layer.name)
        return None
    out = []
    for band in bands or []:
        try:
            mn, mx, mean, stdev = band
            out.append({'min': mn, 'max': mx, 'mean': mean, 'stdev': stdev})
        except (TypeError, ValueError):
            continue
    return out or None


def geometry_field(layer):
    '''Nombre del campo geométrico de la capa (para el SLD del mapa de calor) o None.'''
    try:
        field = utils.get_geometry_field(layer)
        return field.get('field_name') if isinstance(field, dict) else None
    except Exception:
        logger.exception('Error obteniendo el campo geométrico de la capa %s', layer.name)
        return None


IMPORT_TYPES = (None, 'CS', 'MC')
MAX_SLD_BYTES = 5 * 1024 * 1024


def import_sld(layer, upload, name=None, title=None, is_default=False, style_type=None):
    '''
    Importa un fichero SLD como estilo nuevo de la capa (services.sld_import, el mismo que usa la
    administración): sin tipo, sus reglas se convierten en un estilo de expresiones; con 'CS' o
    'MC' se guarda tal cual.
    '''
    if upload is None:
        raise EditorError(_('You must select a file'), 400)
    if getattr(upload, 'size', 0) > MAX_SLD_BYTES:
        raise EditorError(_('The file is too large'), 400)
    if style_type not in IMPORT_TYPES:
        raise EditorError(_('Style type not allowed for this layer'), 400)
    if style_type and style_type not in allowed_types(layer):
        raise EditorError(_('Style type not allowed for this layer'), 400)
    name = _new_style_name(layer, name)
    if Style.objects.filter(name=name).exists():
        raise EditorError(_('There is already a style named') + ' ' + name, 400)
    gs = geoserver_for(layer)
    # Un estilo de GeoServer ajeno a gvSIG con ese nombre no se pisa (ver new_style_name_error)
    name_error = utils.new_style_name_error(gs, name, layer)
    if name_error:
        raise EditorError(name_error, 400)
    from . import services
    try:
        ok = services.sld_import(name, bool(is_default), layer.id, upload, gs, style_type=style_type,
                                 title=(title or '').strip() or None)
    except Exception as exc:
        logger.exception('Editor de simbología: error importando un SLD en la capa %s', layer.name)
        raise EditorError(str(exc) or _('Error importing SLD'), 400)
    if not ok:
        raise EditorError(_('Error importing SLD'), 400)
    gs.reload_nodes()
    style = Style.objects.filter(name=name, stylelayer__layer=layer).first()
    if style is None:
        raise EditorError(_('Error importing SLD'), 400)
    if title and style.title != title.strip():
        style.title = title.strip()
        style.save(update_fields=['title'])
    if style.is_default:
        # Miniatura y caché de teselas del nuevo predeterminado (antes solo reload_nodes)
        _after_save(layer, gs, style, name)
    return style_detail(style)


def style_sld(layer, style):
    '''SLD publicado en GeoServer (como sld_download).'''
    gs = geoserver_for(layer)
    gs_style = gs.getStyle(style.name)
    body = getattr(gs_style, 'sld_body', None) if gs_style is not None else None
    if not body:
        raise EditorError(_('Not found'), 404)
    body = body.decode('utf-8') if isinstance(body, bytes) else body
    if style.type in ('AG', 'MS'):
        body = area_aggregation.embed_in_sld(body, area_aggregation.load(style))
    return body
