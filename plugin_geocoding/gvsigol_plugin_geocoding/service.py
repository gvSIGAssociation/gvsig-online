# -*- coding: utf-8 -*-
"""Punto de entrada único al geocodificador, para la API y para los demás plugins.

    from gvsigol_plugin_geocoding import service
    from gvsigol_plugin_geocoding.access import visible_provider_ids

    ids = visible_provider_ids(request, project_id)     # qué proveedores se pueden consultar
    results = service.search('calle colón', ids)
    if results and results[0]['lon'] is None:           # la sugerencia aún no tiene posición
        results = service.resolve(results[0]['ref'])

Las tres operaciones devuelven una lista de resultados con el mismo formato:

- `provider_id`, `provider_name`
- `label`: dirección o nombre
- `lon`, `lat`: EPSG:4326, o None si no se conocen
- `geometry`: GeoJSON en EPSG:4326, o None
- `properties`: resto de datos del proveedor, distintos en cada uno
- `ref` (solo en `search`): referencia para pedir el detalle con `resolve`
"""
import json
import logging

from django.core import signing

from gvsigol_services.models import Datastore

from . import settings
from .geocoder import Geocoder
from .geocoder_postgres import datastore_params
from .models import DATASTORE_TYPES, Provider

logger = logging.getLogger('gvsigol')

REF_SALT = 'gvsigol_plugin_geocoding.ref'
REF_MAX_AGE = 24 * 3600

# (configuración de los proveedores, geocodificador creado con ella): ver get_geocoder
_cached_geocoder = (None, None)


class InvalidRef(ValueError):
    """La referencia no es de este servidor, está modificada o ha caducado."""


def search(text, provider_ids):
    """Sugerencias para un texto, en el orden de los proveedores."""
    text = (text or '').strip()
    if not text:
        return []
    results = []
    for geocoder, rows in _run(provider_ids, lambda geocoder: geocoder.geocode(text)):
        for row in rows:
            result = _result(geocoder, row)
            result['ref'] = _sign(result['provider_id'], row)
            results.append(result)
    return results


def resolve(ref):
    """Posición y geometría de una sugerencia de `search`. Suele ser una; vacía si el servicio no la encuentra.

    No comprueba permisos: la referencia va firmada y solo se entrega a quien pudo hacer la búsqueda.
    """
    try:
        provider_id, row = signing.loads(ref, salt=REF_SALT, max_age=REF_MAX_AGE)
    except (signing.BadSignature, TypeError, ValueError, AttributeError):
        raise InvalidRef('Invalid or expired reference')
    results = []
    for geocoder, found in _run({provider_id}, lambda geocoder: geocoder.find_fields(_as_sent_by_clients(row))):
        for item in found if isinstance(found, list) else [found]:
            result = _result(geocoder, item)
            result['label'] = result['label'] or str(row.get('address') or '')
            if result['lon'] is not None or result['geometry']:
                results.append(result)
    return results


def reverse(lon, lat, provider_ids, temas=None):
    """Direcciones de un punto en EPSG:4326, según cada proveedor. `temas` solo lo usa el ICV."""
    lon, lat = float(lon), float(lat)
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):  # también descarta nan
        raise ValueError('Invalid coordinates')
    return [_result(geocoder, item, reverse=True)
            for geocoder, found in _run(provider_ids, lambda geocoder: geocoder.lookup(lon, lat, temas=temas))
            for item in (found if isinstance(found, list) else [found])]


def _run(provider_ids, operation):
    return get_geocoder().subset(provider_ids).run(operation)


def _result(geocoder, row, reverse=False):
    result = geocoder.to_result(row, reverse=reverse)
    result['provider_name'] = provider_name(geocoder.provider_of(row))
    return result


def provider_name(provider):
    return provider.category or str(dict(settings.GEOCODING_SUPPORTED_TYPES).get(provider.type, provider.type))


def _sign(provider_id, row):
    row = {key: value for key, value in row.items() if key not in ('image', 'category', 'geom')}
    return signing.dumps([provider_id, row], salt=REF_SALT, compress=True)


def _as_sent_by_clients(row):
    """Los proveedores esperan los campos como los reenvía el visor: texto, y '' en lugar de null."""
    return {key: value if isinstance(value, dict) else '' if value is None else str(value) for key, value in row.items()}


# ---- geocodificador compartido

def _providers_config():
    """Todo lo que, si cambia, obliga a crear de nuevo el geocodificador."""
    providers = list(Provider.objects.filter(is_active=True).order_by('order', 'id').values_list(
        'id', 'type', 'category', 'params', 'image', 'order'))
    datastores = set()
    for _id, provider_type, _category, params, _image, _order in providers:
        if provider_type in DATASTORE_TYPES:
            try:
                datastores.add(int(json.loads(params)['datastore_id']))
            except (KeyError, TypeError, ValueError):
                pass
    if datastores:
        datastores = [(d.pk, datastore_params(d)) for d in Datastore.objects.filter(id__in=datastores).order_by('id')]
    return providers, datastores


def get_geocoder():
    """Geocodificador con los proveedores activos, compartido por las peticiones de este proceso.

    Se compara con la base de datos en cada uso: los cambios hechos desde otro proceso del servidor
    se aplican sin reiniciar.
    """
    global _cached_geocoder
    config = _providers_config()
    cached_config, geocoder = _cached_geocoder
    if geocoder is None or config != cached_config:
        geocoder = Geocoder()
        for provider in Provider.objects.filter(is_active=True).order_by('order', 'id'):
            try:
                geocoder.add_provider(provider)
            except Exception:  # un proveedor mal configurado no deja sin servicio a los demás
                logger.exception('geocoding: no se puede cargar el proveedor %s (%s)', provider.pk, provider.type)
        _cached_geocoder = (config, geocoder)
    return geocoder
