# -*- coding: utf-8 -*-
"""
Vistas de las plantillas de procesos («Nuevo › Desde plantilla…» del listado de geoETL).

  POST etl/templates/realtime/probe/   {url[, source, source_params]} → lo que trae la fuente (sin crear nada)
  POST etl/templates/realtime/create/  {parámetros} → tablas, primera lectura, capas y proceso

Con una fuente de sensores, la conexión «API con clave» elegida (source_params.api) debe ser una de
las que el usuario puede usar en geoETL (403 si no).

Mismos requisitos que el resto de geoETL: sesión iniciada y personal (staff); además, permiso sobre
el almacén y el grupo de capas (los comprueba etl_templates). Los errores para el usuario vuelven
como {"ok": false, "error": "…"} con 400.
"""
import json
import logging

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from gvsigol_auth.utils import staff_required

from . import etl_templates

LOG = logging.getLogger('gvsigol')


def _connection_allowed(request, payload):
    """False si la fuente pide una conexión que el usuario no puede usar en geoETL."""
    source_params = payload.get('source_params')
    name = str(source_params.get('api') or '').strip() if isinstance(source_params, dict) else ''
    if not name or str(payload.get('source') or 'json') == 'json':
        return True
    from .views import get_etl_connections
    return get_etl_connections(request).filter(name=name).exists()


def _forbidden_connection():
    return JsonResponse({'ok': False, 'error': 'No puedes usar esta conexión.'}, status=403)


def _payload(request):
    if request.content_type == 'application/json':
        try:
            return json.loads(request.body or b'{}')
        except ValueError:
            return {}
    return request.POST.dict()


@login_required()
@staff_required
@require_POST
def etl_template_realtime_probe(request):
    payload = _payload(request)
    url = (payload.get('url') or '').strip()
    if not url:
        return JsonResponse({'ok': False, 'error': 'Indica la dirección de la fuente.'}, status=400)
    if not _connection_allowed(request, payload):
        return _forbidden_connection()
    try:
        source, source_params = etl_templates.source_spec(payload)
        if source == 'json':           # misma llamada de siempre
            return JsonResponse(dict(etl_templates.probe_source(url), ok=True))
        return JsonResponse(dict(etl_templates.probe_source(url, source, source_params), ok=True))
    except etl_templates.TemplateError as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)


@login_required()
@staff_required
@require_POST
def etl_template_realtime_create(request):
    payload = _payload(request)
    if not _connection_allowed(request, payload):
        return _forbidden_connection()
    try:
        result = etl_templates.create_realtime_process(request.user, payload)
    except etl_templates.TemplateError as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)
    return JsonResponse(dict(result, ok=True))
