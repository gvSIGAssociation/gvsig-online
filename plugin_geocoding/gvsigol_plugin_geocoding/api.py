# -*- coding: utf-8 -*-
"""API REST del geocodificador (/api/v1/geocoding/). El formato de los resultados es el de service.py."""
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from . import service
from .access import readable_project, visible_provider_ids
from .limits import API_RATE, MAX_QUERY_LENGTH
from .models import Provider


class GeocodingThrottle(SimpleRateThrottle):
    """Limita por IP: los visores públicos también buscan sin usuario."""
    scope = 'gvsigol_plugin_geocoding'
    rate = API_RATE

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


class GeocodingView(APIView):
    """Abierta a usuarios anónimos; access.py decide qué proveedores puede consultar cada uno."""
    authentication_classes = []
    permission_classes = [AllowAny]
    renderer_classes = [JSONRenderer]
    throttle_classes = [GeocodingThrottle]

    def perform_authentication(self, request):
        """access.py identifica al usuario (sesión o token). DRF cambiaría el de la sesión por uno anónimo
        y respondería 401 a un token caducado, también en los visores públicos."""

    def provider_ids(self, request):
        """Proveedores de la petición: los que puede consultar el usuario, los del proyecto y los indicados."""
        project_id = request.query_params.get('project') or None
        if project_id is not None:
            project_id = _integer(project_id, 'project')
            if readable_project(request._request, project_id) is None:
                raise NotFound()
        ids = visible_provider_ids(request._request, project_id)
        wanted = request.query_params.get('providers')
        if wanted:
            ids &= {_integer(value, 'providers') for value in wanted.split(',')}
        return ids


class ProvidersView(GeocodingView):
    """GET ?project= : proveedores disponibles, en el orden configurado."""

    def get(self, request):
        providers = Provider.objects.filter(id__in=self.provider_ids(request)).order_by('order', 'id')
        return Response({'results': [
            {'id': provider.pk, 'type': provider.type, 'name': service.provider_name(provider)} for provider in providers]})


class SearchView(GeocodingView):
    """GET ?q=&project=&providers=1,2 : sugerencias."""

    def get(self, request):
        query = request.query_params.get('q', '')
        if len(query) > MAX_QUERY_LENGTH or '\0' in query:
            raise ValidationError({'q': 'Texto no válido o demasiado largo.'})
        return Response({'results': service.search(query, self.provider_ids(request))})


class ResolveView(GeocodingView):
    """POST {"ref": …} : posición y geometría de una sugerencia de la búsqueda."""

    def post(self, request):
        ref = request.data.get('ref') if hasattr(request.data, 'get') else None
        try:
            return Response({'results': service.resolve(ref)})
        except service.InvalidRef:
            raise ValidationError({'ref': 'Referencia no válida o caducada.'})


class ReverseView(GeocodingView):
    """GET ?lon=&lat=&project=&providers=&temas= : direcciones de un punto en EPSG:4326."""

    def get(self, request):
        params = request.query_params
        ids = self.provider_ids(request)
        try:
            results = service.reverse(params.get('lon'), params.get('lat'), ids, temas=params.get('temas') or None)
        except (TypeError, ValueError):
            raise ValidationError({'lon, lat': 'Coordenadas no válidas.'})
        return Response({'results': results})


def _integer(value, name):
    try:
        number = int(value)
    except ValueError:
        number = 0
    if not 0 < number < 2 ** 31:
        raise ValidationError({name: 'Identificador no válido.'})
    return number
