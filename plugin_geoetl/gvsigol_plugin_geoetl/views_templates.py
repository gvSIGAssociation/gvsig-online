# -*- coding: utf-8 -*-
"""
Vistas de las plantillas de procesos («Nuevo › Desde plantilla…» del listado de geoETL).

  POST etl/templates/realtime/probe/   {url}        → lo que trae la fuente (sin crear nada)
  POST etl/templates/realtime/create/  {parámetros} → tablas, primera lectura, capas y proceso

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
    url = (_payload(request).get('url') or '').strip()
    if not url:
        return JsonResponse({'ok': False, 'error': 'Indica la dirección de la fuente.'}, status=400)
    try:
        return JsonResponse(dict(etl_templates.probe_source(url), ok=True))
    except etl_templates.TemplateError as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)


@login_required()
@staff_required
@require_POST
def etl_template_realtime_create(request):
    try:
        result = etl_templates.create_realtime_process(request.user, _payload(request))
    except etl_templates.TemplateError as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)
    return JsonResponse(dict(result, ok=True))
