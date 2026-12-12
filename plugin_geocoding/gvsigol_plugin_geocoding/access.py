# -*- coding: utf-8 -*-
"""Acceso a los proveedores que consultan tablas propias.

Los servicios externos (Nominatim, CartoCiudad, Google...) devuelven datos públicos y no se
restringen. Los de OWN_DATA_TYPES leen tablas de un almacén de datos: solo responden a quien
puede ver alguno de los proyectos en los que está asignado el proveedor.
"""
import logging

from django.core import signing
from rest_framework.request import Request
from rest_framework.settings import api_settings

from gvsigol_core.utils import get_user_projects

from .models import OWN_DATA_TYPES, Provider

logger = logging.getLogger('gvsigol')

TOKEN_SALT = 'gvsigol_plugin_geocoding.suggestion'
TOKEN_MAX_AGE = 24 * 3600


def _authenticated_request(request):
    """La petición con su usuario: el de la sesión o, si no hay, el del token de la SPA.

    Estas vistas no son de DRF, así que la cabecera Authorization no se procesa sola. Un token
    ausente o no válido equivale a un usuario anónimo: algunos clientes envían «JWT null».
    """
    if request.user.is_authenticated or not request.META.get('HTTP_AUTHORIZATION'):
        return request
    drf_request = Request(request, authenticators=[cls() for cls in api_settings.DEFAULT_AUTHENTICATION_CLASSES])
    try:
        if drf_request.user and drf_request.user.is_authenticated:
            return drf_request
    except Exception as e:
        logger.info('geocoding: token no válido, se trata como anónimo (%s)', type(e).__name__)
    return request


def allowed_provider_ids(request):
    """Ids de los proveedores de OWN_DATA_TYPES que puede consultar el usuario de la petición."""
    restricted = Provider.objects.filter(type__in=OWN_DATA_TYPES)
    if not restricted.exists():
        return set()  # evita validar el token cuando no hace falta
    request = _authenticated_request(request)
    if request.user.is_authenticated and request.user.is_superuser:
        return set(restricted.values_list('id', flat=True))
    return set(restricted.filter(projects__in=get_user_projects(request)).values_list('id', flat=True))


def readable_project(request, project_id):
    """El proyecto, si el usuario de la petición puede verlo; si no existe o no puede, None."""
    request = _authenticated_request(request)
    return get_user_projects(request).filter(id=project_id).first()


def visible_provider_ids(request=None, project_id=None):
    """Ids de los proveedores activos que se pueden consultar.

    - Con `request`, los de su usuario; sin ella, los de un usuario anónimo.
    - Con `project_id`, además, solo los de ese proyecto. Sin `request` no se comprueba el acceso al
      proyecto: quien llama responde de que su usuario puede verlo (p. ej. un formulario de chatreports).
    """
    providers = Provider.objects.filter(is_active=True)
    if project_id is not None:
        if request is not None and readable_project(request, project_id) is None:
            return set()
        return set(providers.filter(projects=project_id).values_list('id', flat=True))
    public = set(providers.exclude(type__in=OWN_DATA_TYPES).values_list('id', flat=True))
    if request is not None:
        return public | allowed_provider_ids(request)
    return public | set(providers.filter(projects__is_public=True).values_list('id', flat=True))


def sign_suggestions(suggestions):
    """Añade a las sugerencias de «postgres» una firma que permite pedir después su detalle."""
    for suggestion in suggestions:
        if suggestion.get('source') == 'postgres' and suggestion.get('provider_id'):
            suggestion['token'] = signing.dumps(
                [suggestion['provider_id'], str(suggestion.get('address'))], salt=TOKEN_SALT)
    return suggestions


def provider_id_from_token(token, address):
    """Id del proveedor de una sugerencia firmada, o None si la firma no vale para esa dirección."""
    if not token:
        return None
    try:
        provider_id, signed_address = signing.loads(token, salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
    except (signing.BadSignature, TypeError, ValueError):
        return None
    return provider_id if signed_address == address else None
