# -*- coding: utf-8 -*-
"""
Catálogo de mapas base predefinidos para las capas externas.

Cada entrada describe un servicio libre (licencia abierta, sin clave y sin restricción de uso
comercial) ya comprobado: tipo, URL de capacidades, capa, rejilla, formato, zoom máximo,
atribución y miniatura. El formulario de capa externa lo usa para rellenar los mismos campos que
se rellenan a mano, así que la capa que se guarda es una WMTS/XYZ normal; lo único propio es la
clave ``catalog_id`` en ``external_params``.

Al servir la configuración del proyecto, ``enrich_external_params`` añade a ``external_params``
el nombre, la atribución y la miniatura de la entrada (y ``max_zoom`` si la capa no lo tiene).
Si la capa no tiene ``catalog_id`` o la entrada no existe en este despliegue, no se toca nada.

Configuración del despliegue (variables de entorno, todas opcionales):

    BASEMAP_CATALOG_ENABLED       false = no se ofrece el catálogo en el formulario
    BASEMAP_CATALOG_DISABLED      ids o proveedores que se quitan del catálogo (lista separada por comas)
    BASEMAP_CATALOG_ENABLE        ids o proveedores desactivados por defecto que se activan
                                  (p. ej. «esri,carto» o «carto_positron,esri_light_gray»)
    BASEMAP_CATALOG_EXTRA_FILE    ruta a un JSON con una lista de entradas propias (mismas claves)

Las rejillas son siempre las de EPSG:3857 (GoogleMapsCompatible): son las únicas que el visor 3D
(Cesium) admite y OpenLayers las reproyecta si el proyecto usa otro sistema.

Impresión en otros sistemas: MapFish Print no reproyecta teselas, así que una WMTS solo se imprime
en un CRS si la capa tiene una matriz en ese CRS. Para las capas que no la tienen, la entrada puede
indicar en ``print_wms`` (``{'url': ..., 'layers': ...}``) un WMS equivalente del mismo proveedor;
``enrich_external_params`` lo publica como ``catalog_print_wms`` y el visor lo usa al imprimir.

Las miniaturas (static/img/basemaps/*.png, 152 px) son recortes de teselas de cada servicio, con
la misma licencia y atribución que la entrada: IGN y EOX 2016 CC BY 4.0, NASA GIBS sin restricción,
OpenStreetMap © OpenStreetMap contributors (ODbL).

Proveedores con condiciones propias (Esri y CARTO, ``terms_url``): no son libres en sentido
estricto (límites de uso, uso comercial con licencia, atribución obligatoria). Sus miniaturas no
se guardan en el repositorio: son una tesela del propio servicio. El aviso del formulario enlaza
a sus condiciones; cada cliente debe aceptarlas antes de usarlas.
"""
import copy
import json
import logging

from django.conf import settings
from django.templatetags.static import static
from django.utils.translation import pgettext_lazy

logger = logging.getLogger('gvsigol')


def _(text):
    return pgettext_lazy('basemap', text)

#: Clave de external_params con el id de la entrada del catálogo
CATALOG_ID_KEY = 'catalog_id'

#: Claves que añade enrich_external_params (nunca se guardan en la base de datos)
ENRICHED_KEYS = ('catalog_name', 'catalog_category', 'catalog_role', 'catalog_attribution',
                 'catalog_attribution_url', 'catalog_attribution_short', 'catalog_thumbnail',
                 'catalog_terms_url', 'catalog_print_wms')

CATEGORIES = (
    ('light', _('Light')),
    ('dark', _('Dark')),
    ('relief', _('Relief')),
    ('image', _('Imagery')),
    ('topo', _('Topographic')),
    ('labels', _('Labels')),
    ('global', _('World')),
)

_IGN_ATTRIBUTION = 'CC BY 4.0 scne.es · © Instituto Geográfico Nacional'
_IGN_ATTRIBUTION_URL = 'https://www.scne.es/'
# Versión corta para la pastilla del visor cuando falta sitio (la completa va en la ayuda emergente)
_IGN_ATTRIBUTION_SHORT = '© IGN · CC BY 4.0'

#: Entradas del catálogo. ``role``: 'base' (grupo de mapas base) u 'overlay' (va encima de las
#: capas temáticas, en un grupo normal). ``default``: False = solo si el despliegue lo activa.
_BUILTIN = (
    {
        'id': 'ign_base_gris',
        'name': _('IGN gray base map'),
        'provider': 'IGN',
        'category': 'light',
        'role': 'base',
        'type': 'WMTS',
        'url': 'https://www.ign.es/wmts/ign-base',
        'layer': 'IGNBase-gris',
        'matrixset': 'GoogleMapsCompatible',
        'format': 'image/jpeg',
        'max_zoom': 20,
        'print_wms': {'url': 'https://www.ign.es/wms-inspire/ign-base', 'layers': 'IGNBaseTodo-gris'},
        'attribution': _IGN_ATTRIBUTION,
        'attribution_url': _IGN_ATTRIBUTION_URL,
        'attribution_short': _IGN_ATTRIBUTION_SHORT,
        'license': 'CC BY 4.0',
        'thumbnail': 'ign_base_gris.png',
        'default': True,
    },
    {
        'id': 'ign_base_simplificado',
        'name': _('IGN simplified base map'),
        'provider': 'IGN',
        'category': 'light',
        'role': 'base',
        'type': 'WMTS',
        'url': 'https://www.ign.es/wmts/ign-base',
        'layer': 'IGNBaseSimplificado',
        'matrixset': 'GoogleMapsCompatible',
        'format': 'image/png',
        'max_zoom': 20,
        'attribution': _IGN_ATTRIBUTION,
        'attribution_url': _IGN_ATTRIBUTION_URL,
        'attribution_short': _IGN_ATTRIBUTION_SHORT,
        'license': 'CC BY 4.0',
        'thumbnail': 'ign_base_simplificado.png',
        'default': True,
    },
    {
        'id': 'ign_base_todo',
        'name': _('IGN base map'),
        'provider': 'IGN',
        'category': 'light',
        'role': 'base',
        'type': 'WMTS',
        'url': 'https://www.ign.es/wmts/ign-base',
        'layer': 'IGNBaseTodo',
        'matrixset': 'GoogleMapsCompatible',
        'format': 'image/jpeg',
        'max_zoom': 20,
        'attribution': _IGN_ATTRIBUTION,
        'attribution_url': _IGN_ATTRIBUTION_URL,
        'attribution_short': _IGN_ATTRIBUTION_SHORT,
        'license': 'CC BY 4.0',
        'thumbnail': 'ign_base_todo.png',
        'default': True,
    },
    {
        'id': 'ign_mtn',
        'name': _('IGN raster map (MTN)'),
        'provider': 'IGN',
        'category': 'topo',
        'role': 'base',
        'type': 'WMTS',
        'url': 'https://www.ign.es/wmts/mapa-raster',
        'layer': 'MTN',
        'matrixset': 'GoogleMapsCompatible',
        'format': 'image/jpeg',
        'max_zoom': 20,
        'attribution': _IGN_ATTRIBUTION,
        'attribution_url': _IGN_ATTRIBUTION_URL,
        'attribution_short': _IGN_ATTRIBUTION_SHORT,
        'license': 'CC BY 4.0',
        'thumbnail': 'ign_mtn.png',
        'default': True,
    },
    {
        'id': 'ign_relieve',
        'name': _('IGN shaded relief'),
        'provider': 'IGN',
        'category': 'relief',
        'role': 'base',
        'type': 'WMTS',
        'url': 'https://servicios.idee.es/wmts/mdt',
        'layer': 'Relieve',
        'matrixset': 'GoogleMapsCompatible',
        'format': 'image/jpeg',
        'max_zoom': 20,
        'attribution': _IGN_ATTRIBUTION,
        'attribution_url': _IGN_ATTRIBUTION_URL,
        'attribution_short': _IGN_ATTRIBUTION_SHORT,
        'license': 'CC BY 4.0',
        'thumbnail': 'ign_relieve.png',
        'default': True,
    },
    {
        'id': 'ign_pnoa',
        'name': _('PNOA orthophoto'),
        'provider': 'IGN',
        'category': 'image',
        'role': 'base',
        'type': 'WMTS',
        'url': 'https://www.ign.es/wmts/pnoa-ma',
        'layer': 'OI.OrthoimageCoverage',
        'matrixset': 'GoogleMapsCompatible',
        'format': 'image/jpeg',
        'max_zoom': 20,
        'attribution': _IGN_ATTRIBUTION,
        'attribution_url': _IGN_ATTRIBUTION_URL,
        'attribution_short': _IGN_ATTRIBUTION_SHORT,
        'license': 'CC BY 4.0',
        'thumbnail': 'ign_pnoa.png',
        'default': True,
    },
    {
        'id': 'ign_etiquetas',
        'name': _('IGN place names and roads'),
        'provider': 'IGN',
        'category': 'labels',
        'role': 'overlay',
        'type': 'WMTS',
        'url': 'https://www.ign.es/wmts/ign-base',
        'layer': 'IGNBaseOrto',
        'matrixset': 'GoogleMapsCompatible',
        'format': 'image/png',
        'max_zoom': 20,
        'attribution': _IGN_ATTRIBUTION,
        'attribution_url': _IGN_ATTRIBUTION_URL,
        'attribution_short': _IGN_ATTRIBUTION_SHORT,
        'license': 'CC BY 4.0',
        'thumbnail': 'ign_etiquetas.png',
        'default': True,
    },
    {
        'id': 'eox_s2cloudless_2016',
        'name': _('Sentinel-2 cloudless 2016'),
        'provider': 'EOX',
        'category': 'image',
        'role': 'base',
        'type': 'WMTS',
        'url': 'https://tiles.maps.eox.at/wmts/1.0.0/WMTSCapabilities.xml',
        'layer': 's2cloudless_3857',
        'matrixset': 'GoogleMapsCompatible',
        'format': 'image/jpeg',
        'max_zoom': 15,
        'attribution': 'Sentinel-2 cloudless by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2016)',
        'attribution_url': 'https://s2maps.eu',
        'attribution_short': '© EOX · Copernicus 2016',
        'license': 'CC BY 4.0',
        'thumbnail': 'eox_s2cloudless_2016.png',
        'default': True,
    },
    # Capacidades de NASA GIBS: ~6 MB con miles de capas; desactivadas hasta comprobar que el
    # formulario las carga con soltura.
    {
        'id': 'nasa_bluemarble_relief',
        'name': _('Blue Marble relief and bathymetry'),
        'provider': 'NASA GIBS',
        'category': 'global',
        'role': 'base',
        'type': 'WMTS',
        'url': 'https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/1.0.0/WMTSCapabilities.xml',
        'layer': 'BlueMarble_ShadedRelief_Bathymetry',
        'matrixset': 'GoogleMapsCompatible_Level8',
        'format': 'image/jpeg',
        'max_zoom': 8,
        'attribution': 'Imagery courtesy of NASA EOSDIS GIBS',
        'attribution_url': 'https://earthdata.nasa.gov/gibs',
        'attribution_short': 'NASA EOSDIS GIBS',
        'license': 'NASA (no restrictions)',
        'thumbnail': 'nasa_bluemarble_relief.png',
        'default': False,
    },
    {
        'id': 'nasa_city_lights',
        'name': _('Night lights 2012'),
        'provider': 'NASA GIBS',
        'category': 'global',
        'role': 'base',
        'type': 'WMTS',
        'url': 'https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/1.0.0/WMTSCapabilities.xml',
        'layer': 'VIIRS_CityLights_2012',
        'matrixset': 'GoogleMapsCompatible_Level8',
        'format': 'image/jpeg',
        'max_zoom': 8,
        'attribution': 'Imagery courtesy of NASA EOSDIS GIBS',
        'attribution_url': 'https://earthdata.nasa.gov/gibs',
        'attribution_short': 'NASA EOSDIS GIBS',
        'license': 'NASA (no restrictions)',
        'thumbnail': 'nasa_city_lights.png',
        'default': False,
    },
)

# --- OpenStreetMap -------------------------------------------------------------------------------
# Tipo OSM de siempre con la URL vacía: OpenLayers, Cesium y la impresión ya usan
# tile.openstreetmap.org por defecto (Cesium añade él la plantilla, así que no puede llevarla).
# Datos ODbL con atribución obligatoria; el servidor de teselas tiene su política de uso
# (sin uso intensivo): terms_url activa el aviso del formulario y la atribución siempre visible.
_BUILTIN = _BUILTIN + (
    {
        'id': 'osm_standard',
        'name': _('OpenStreetMap'),
        'provider': 'OpenStreetMap',
        'category': 'topo',
        'role': 'base',
        'type': 'OSM',
        'url': '',
        'max_zoom': 19,
        'attribution': '© OpenStreetMap contributors',
        'attribution_url': 'https://www.openstreetmap.org/copyright',
        'attribution_short': '© OpenStreetMap',
        'license': 'ODbL',
        'terms_url': 'https://operations.osmfoundation.org/policies/tiles/',
        # Local: el servidor de OSM bloquea las teselas pedidas desde la administración
        # (política de uso); recorte de una tesela, © OpenStreetMap contributors (ODbL)
        'thumbnail': 'osm_standard.png',
        'default': True,
    },
)

# --- Proveedores con condiciones de uso propias ------------------------------------------------
#: Desactivados por defecto (decisión 03/12): solo los despliegues cuyo cliente haya aceptado las
#: condiciones del proveedor los activan con BASEMAP_CATALOG_ENABLE (ids o proveedor: esri, carto).
#: Hoy no piden clave. Su atribución no se pliega en el visor y la impresión avisa si la plantilla
#: no la puede llevar (catalog_terms_url).
_THIRD_PARTY_DEFAULT = False

# Tesela de muestra para la miniatura (València, nivel 10): se pide al propio servicio
_THUMB_Z, _THUMB_X, _THUMB_Y = 10, 510, 389

_ESRI_ROOT = 'https://server.arcgisonline.com/ArcGIS/rest/services/'
_ESRI_TERMS = 'https://www.esri.com/en-us/legal/terms/full-master-agreement'
_ESRI_SHORT = 'Powered by Esri'


def _esri(entry_id, name, category, service, sources, max_zoom, role='base'):
    url = _ESRI_ROOT + service + '/MapServer/tile/{z}/{y}/{x}'
    return {
        'id': entry_id,
        'name': name,
        'provider': 'Esri',
        'category': category,
        'role': role,
        'type': 'XYZ',
        'url': url,
        'max_zoom': max_zoom,
        'attribution': 'Powered by Esri · ' + sources,
        'attribution_url': 'https://www.esri.com/',
        'attribution_short': _ESRI_SHORT,
        'license': _('Esri terms of use'),
        'terms_url': _ESRI_TERMS,
        'thumbnail': url.format(z=_THUMB_Z, x=_THUMB_X, y=_THUMB_Y),
        'default': _THIRD_PARTY_DEFAULT,
    }


_CARTO_ROOT = 'https://basemaps.cartocdn.com/'
_CARTO_TERMS = 'https://carto.com/legal'


def _carto(entry_id, name, category, style, max_zoom=20, role='base'):
    # Sin subdominios {a-d}: el visor 3D (Cesium) no entiende ese formato
    url = _CARTO_ROOT + style + '/{z}/{x}/{y}.png'
    return {
        'id': entry_id,
        'name': name,
        'provider': 'CARTO',
        'category': category,
        'role': role,
        'type': 'XYZ',
        'url': url,
        'max_zoom': max_zoom,
        'attribution': '© OpenStreetMap contributors © CARTO',
        'attribution_url': 'https://carto.com/attributions',
        'attribution_short': '© OpenStreetMap · © CARTO',
        'license': _('CARTO terms of use'),
        'terms_url': _CARTO_TERMS,
        'thumbnail': url.format(z=_THUMB_Z, x=_THUMB_X, y=_THUMB_Y),
        'default': _THIRD_PARTY_DEFAULT,
    }


_ESRI_SOURCES_CANVAS = 'Esri, HERE, Garmin, © OpenStreetMap contributors, and the GIS user community'

_BUILTIN = _BUILTIN + (
    _carto('carto_positron', _('CARTO Positron (light)'), 'light', 'light_all'),
    _carto('carto_positron_nolabels', _('CARTO Positron without labels'), 'light', 'light_nolabels'),
    _carto('carto_dark_matter', _('CARTO Dark Matter (dark)'), 'dark', 'dark_all'),
    _carto('carto_voyager', _('CARTO Voyager'), 'light', 'rastertiles/voyager'),
    _carto('carto_labels', _('CARTO labels'), 'labels', 'light_only_labels', role='overlay'),
    _esri('esri_world_imagery', _('Esri World Imagery'), 'image', 'World_Imagery',
          'Esri, Vantor, Earthstar Geographics, and the GIS User Community', 19),
    _esri('esri_light_gray', _('Esri light gray canvas'), 'light', 'Canvas/World_Light_Gray_Base',
          _ESRI_SOURCES_CANVAS, 16),
    _esri('esri_dark_gray', _('Esri dark gray canvas'), 'dark', 'Canvas/World_Dark_Gray_Base',
          _ESRI_SOURCES_CANVAS, 16),
    _esri('esri_topo', _('Esri topographic'), 'topo', 'World_Topo_Map',
          'Esri, HERE, Garmin, Intermap, USGS, FAO, NPS, and the GIS User Community', 19),
    _esri('esri_streets', _('Esri streets'), 'topo', 'World_Street_Map',
          'Esri, HERE, Garmin, USGS, Intermap, and the GIS User Community', 19),
    _esri('esri_hillshade', _('Esri hillshade'), 'relief', 'Elevation/World_Hillshade',
          'Esri, Vantor, Airbus DS, USGS, NGA, NASA, CGIAR, and the GIS User Community', 16),
)

_REQUIRED_KEYS = ('id', 'name', 'type', 'url')
_SUPPORTED_TYPES = ('WMTS', 'XYZ', 'WMS', 'OSM')


def _setting(name, default):
    return getattr(settings, name, default)


def is_enabled():
    """El formulario ofrece el catálogo salvo que el despliegue lo desactive."""
    return bool(_setting('BASEMAP_CATALOG_ENABLED', True))


def _extra_entries():
    path = _setting('BASEMAP_CATALOG_EXTRA_FILE', '') or ''
    if not path:
        return []
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
    except Exception:
        logger.exception('BASEMAP_CATALOG_EXTRA_FILE no se puede leer: %s', path)
        return []
    if not isinstance(data, list):
        logger.error('BASEMAP_CATALOG_EXTRA_FILE debe contener una lista de entradas: %s', path)
        return []
    entries = []
    for item in data:
        if not isinstance(item, dict) or any(not item.get(k) for k in _REQUIRED_KEYS):
            logger.error('Entrada del catálogo de mapas base sin %s: %r', '/'.join(_REQUIRED_KEYS), item)
            continue
        if item.get('type') not in _SUPPORTED_TYPES:
            logger.error('Entrada del catálogo de mapas base con tipo no admitido: %r', item)
            continue
        entry = dict(item)
        entry.setdefault('role', 'base')
        entry.setdefault('category', 'light')
        entry['default'] = True
        entries.append(entry)
    return entries


def get_catalog():
    """Entradas activas en este despliegue, en orden. Nunca lanza excepciones."""
    try:
        # Ids o nombres de proveedor (sin distinguir mayúsculas): «esri» activa todas las de Esri
        disabled = {str(v).strip().lower() for v in (_setting('BASEMAP_CATALOG_DISABLED', []) or [])}
        enabled = {str(v).strip().lower() for v in (_setting('BASEMAP_CATALOG_ENABLE', []) or [])}
        disabled.discard('')
        enabled.discard('')
        entries = []
        seen = set()
        for entry in list(_BUILTIN) + _extra_entries():
            eid = entry['id']
            keys = {eid.lower(), str(entry.get('provider') or '').lower()}
            if eid in seen or keys & disabled:
                continue
            if not entry.get('default', True) and not keys & enabled:
                continue
            seen.add(eid)
            entries.append(entry)
        return entries
    except Exception:
        logger.exception('Error al montar el catálogo de mapas base')
        return []


def get_entry(entry_id):
    """Entrada activa con ese id, o None."""
    if not entry_id or not isinstance(entry_id, str):
        return None
    for entry in get_catalog():
        if entry['id'] == entry_id:
            return entry
    return None


def get_known_entry(entry_id):
    """Entrada con ese id aunque el despliegue no la ofrezca (desactivada o no activada).

    Para las capas ya guardadas: si se quita una entrada del catálogo, su capa debe seguir
    mostrando la atribución (obligatoria en Esri y CARTO). Activa primero; luego las internas y
    las del fichero extra.
    """
    entry = get_entry(entry_id)
    if entry or not entry_id or not isinstance(entry_id, str):
        return entry
    try:
        for candidate in list(_BUILTIN) + _extra_entries():
            if candidate['id'] == entry_id:
                return candidate
    except Exception:
        logger.exception('Error al buscar la entrada %s del catálogo de mapas base', entry_id)
    return None


def _absolute(url):
    """La SPA puede servirse desde otro origen (yarn start): las rutas van con BASE_URL."""
    if not url or not url.startswith('/') or url.startswith('//'):
        return url
    base = (_setting('BASE_URL', '') or '').rstrip('/')
    return base + url


def thumbnail_url(entry):
    """URL absoluta de la miniatura: la que traiga la entrada o la estática del catálogo."""
    thumb = entry.get('thumbnail') or ''
    if not thumb:
        return ''
    if thumb.startswith('http://') or thumb.startswith('https://'):
        return thumb
    try:
        if thumb.startswith('/'):
            return _absolute(thumb)
        return _absolute(static('img/basemaps/' + thumb))
    except Exception:
        return ''


def print_wms(entry):
    """WMS equivalente para imprimir la entrada en otros CRS (``{'url', 'layers'}``), o None.

    La entrada puede venir del fichero extra del despliegue: solo se acepta una URL http(s) y un
    nombre de capa no vacío.
    """
    value = entry.get('print_wms') if isinstance(entry, dict) else None
    if not isinstance(value, dict):
        return None
    url = value.get('url')
    layers = value.get('layers')
    if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
        return None
    if not isinstance(layers, str) or not layers.strip():
        return None
    return {'url': url, 'layers': layers.strip()}


def serialize_entry(entry):
    """Entrada lista para JSON (textos traducidos al idioma activo)."""
    data = {k: v for k, v in entry.items() if k not in ('name', 'thumbnail', 'default')}
    data['name'] = str(entry.get('name', ''))
    if entry.get('license') is not None:
        data['license'] = str(entry['license'])
    data['thumbnail'] = thumbnail_url(entry)
    return data


def serialize_catalog():
    """Catálogo activo listo para JSON, más las categorías que tienen alguna entrada."""
    entries = [serialize_entry(e) for e in get_catalog()]
    used = {e.get('category') for e in entries}
    return {
        'categories': [{'id': cid, 'label': str(label)} for cid, label in CATEGORIES if cid in used],
        'entries': entries,
    }


def entry_matches_params(entry, layer_type, params):
    """La capa sigue apuntando al servicio de la entrada (mismo tipo, URL y capa)."""
    if not entry or entry.get('type') != layer_type:
        return False
    url = (params.get('url') or '').split('?')[0].rstrip('/')
    if url != (entry.get('url') or '').split('?')[0].rstrip('/'):
        return False
    if entry.get('layer') and params.get('layers') != entry.get('layer'):
        return False
    return True


def catalog_params_from_post(post, layer_type, params, prev_params=None):
    """Claves del catálogo que hay que guardar en external_params al crear o editar una capa.

    - Si el formulario envía ``catalog_id`` y la capa coincide con esa entrada: se guarda el id
      (y ``max_zoom`` de la entrada).
    - Si lo envía vacío, o no coincide: no se guarda nada (la capa queda como una normal).
    - Si no lo envía (formularios antiguos): se conserva el de antes mientras la capa siga
      apuntando al mismo servicio.
    """
    result = {}
    try:
        if CATALOG_ID_KEY in post:
            entry = get_entry(post.get(CATALOG_ID_KEY))
        else:
            prev_params = prev_params or {}
            entry = get_entry(prev_params.get(CATALOG_ID_KEY))
        if entry and entry_matches_params(entry, layer_type, params):
            result[CATALOG_ID_KEY] = entry['id']
            if entry.get('max_zoom') is not None:
                result['max_zoom'] = int(entry['max_zoom'])
    except Exception:
        logger.exception('Error al leer catalog_id del formulario de capa externa')
        return {}
    return result


def enrich_external_params(params):
    """Copia de ``params`` con los datos de su entrada del catálogo, si la tiene.

    No modifica el diccionario recibido. Sin ``catalog_id`` o con un id que este despliegue no
    tiene, devuelve los mismos datos. Nunca lanza excepciones.
    """
    if not isinstance(params, dict) or not params.get(CATALOG_ID_KEY):
        return params
    try:
        entry = get_known_entry(params.get(CATALOG_ID_KEY))
        if not entry:
            return params
        enriched = copy.copy(params)
        enriched['catalog_name'] = str(entry.get('name', ''))
        enriched['catalog_category'] = entry.get('category', '')
        enriched['catalog_role'] = entry.get('role', 'base')
        enriched['catalog_attribution'] = entry.get('attribution', '')
        enriched['catalog_attribution_url'] = entry.get('attribution_url', '')
        enriched['catalog_attribution_short'] = entry.get('attribution_short') or entry.get('attribution', '')
        enriched['catalog_thumbnail'] = thumbnail_url(entry)
        # Proveedor con condiciones propias: atribución obligatoria siempre visible (y en papel)
        enriched['catalog_terms_url'] = entry.get('terms_url', '')
        enriched['catalog_print_wms'] = print_wms(entry)
        if enriched.get('max_zoom') is None and entry.get('max_zoom') is not None:
            enriched['max_zoom'] = int(entry['max_zoom'])
        return enriched
    except Exception:
        logger.exception('Error al completar external_params con el catálogo de mapas base')
        return params


def picker_data():
    """Datos para el selector del formulario de alta, o None si no hay que mostrarlo."""
    try:
        if not is_enabled():
            return None
        data = serialize_catalog()
        return data if data['entries'] else None
    except Exception:
        logger.exception('Error al preparar el catálogo de mapas base para el formulario')
        return None


def layer_summary(external_params):
    """Resumen de la entrada del catálogo de una capa (texto JSON o dict de external_params).

    Para el aviso de solo lectura de la edición. None si la capa no es del catálogo, la entrada
    ya no existe en este despliegue o la capa dejó de apuntar a ese servicio.
    """
    try:
        params = json.loads(external_params) if isinstance(external_params, str) else external_params
        if not isinstance(params, dict) or not params.get(CATALOG_ID_KEY):
            return None
        entry = get_entry(params.get(CATALOG_ID_KEY))
        if not entry:
            return None
        return serialize_entry(entry)
    except Exception:
        logger.exception('Error al leer el catálogo de mapas base de una capa')
        return None
