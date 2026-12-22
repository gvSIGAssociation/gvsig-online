"""Vistas para lanzar procesos desde fuera (ver etl_api) y para gestionar su token desde la lista."""
import json
import logging
import math

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from rest_framework import status as http
from rest_framework.exceptions import ParseError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from gvsigol_auth.utils import staff_required

from . import etl_api
from . import settings as settings_geoetl
from .models import ETLrun, ETLstatus, ETLworkspaces

logger = logging.getLogger('gvsigol')

RUNNING = ('Running', 'Stopping')


def _error(code, message, **extra):
    body = {'error': message}
    body.update(extra)
    return Response(body, status=code)


def _workspace_for_call(request, id_ws):
    """El proceso, si la llamada puede usarlo. Devuelve (ws, None) o (None, respuesta de error)."""
    ws = ETLworkspaces.objects.filter(pk=id_ws).first()
    # Mismo mensaje para «no existe», «no activado» y «token incorrecto»: no se da pista de qué falla
    if ws is None or not ws.api_enabled or not etl_api.token_matches(ws, request.META.get(etl_api.TOKEN_HEADER)):
        return None, _error(http.HTTP_403_FORBIDDEN,
                            'The workflow does not accept external calls or the %s header is wrong.'
                            % etl_api.TOKEN_HEADER_NAME)
    if not (ws.can_execute(request.user) or ws.can_edit(request.user) or ws.can_edit_restrictedly(request.user)):
        return None, _error(http.HTTP_403_FORBIDDEN, 'You do not have permission to run this workflow.')
    return ws, None


def _current_status(ws):
    """Estado del proceso, saneado con Celery (una fila Running cuya tarea ya acabó deja de bloquear)."""
    from .views import _heal_etl_status_from_celery
    return _heal_etl_status_from_celery(ETLstatus.objects.filter(id_ws=ws.pk).first())


def _status_payload(ws, status_row=None):
    status_row = status_row if status_row is not None else _current_status(ws)
    if status_row is None:
        return {'workflow': ws.pk, 'name': ws.name, 'status': None}
    duration = None
    if status_row.last_end and status_row.last_exec and status_row.last_end >= status_row.last_exec:
        duration = int(round((status_row.last_end - status_row.last_exec).total_seconds()))
    return {
        'workflow': ws.pk,
        'name': ws.name,
        'status': status_row.status or None,
        'message': status_row.message or '',
        'started_at': status_row.last_exec.isoformat() if status_row.last_exec else None,
        'ended_at': status_row.last_end.isoformat() if status_row.last_end else None,
        'duration': duration,
    }


class WorkflowRunView(APIView):
    """POST /gvsigonline/etl/api/workflows/<id>/run/  — lanza el proceso.

    Cuerpo opcional: {"parameters": {"clave": valor}} con parámetros de usuario ya definidos en el proceso.
    Respuestas: 202 lanzado, 400 parámetros no válidos, 403 sin permiso, 409 ya en marcha, 429 demasiado pronto.
    """
    permission_classes = (IsAuthenticated,)

    def post(self, request, id_ws):
        ws, error = _workspace_for_call(request, id_ws)
        if error:
            return error
        # Cuerpo vacío, JSON o formulario (los parsers de DRF); un JSON mal formado ya responde 400
        try:
            body = request.data
        except ParseError:
            return _error(http.HTTP_400_BAD_REQUEST, 'The body must be JSON.')
        if body and not hasattr(body, 'get'):
            return _error(http.HTTP_400_BAD_REQUEST, 'The body must be a JSON object.')
        overrides = body.get('parameters') if body else None
        try:
            params = etl_api.run_parameters(ws, overrides)
        except etl_api.InvalidParameters as e:
            return _error(http.HTTP_400_BAD_REQUEST, str(e))

        with transaction.atomic():
            ws = ETLworkspaces.objects.select_for_update().get(pk=ws.pk)
            status_row = _current_status(ws)
            if status_row is not None and status_row.status in RUNNING:
                return _error(http.HTTP_409_CONFLICT, 'The workflow is already running.')
            now = timezone.now()
            interval = settings_geoetl.ETL_API_MIN_INTERVAL
            if ws.api_last_call and interval:
                wait = interval - (now - ws.api_last_call).total_seconds()
                if wait > 0:
                    response = _error(http.HTTP_429_TOO_MANY_REQUESTS,
                                      'Too many calls: wait %s s before running this workflow again.' % math.ceil(wait),
                                      retry_after=math.ceil(wait))
                    response['Retry-After'] = str(math.ceil(wait))
                    return response
            ws.api_last_call = now
            ws.save(update_fields=['api_last_call'])

        # Igual que «Ejecutar» en la lista: el canvas guardado y los permisos de conexión del dueño
        from .tasks import run_canvas_background
        from .views import _mark_etl_running, _store_etl_celery_task_id
        _mark_etl_running(ws.pk, request.user.username, ws_name=ws.name)
        async_result = run_canvas_background.apply_async(kwargs={
            'jsonCanvas': json.loads(ws.workspace),
            'id_ws': ws.pk,
            'username': request.user.username,
            'auth_username': ws.username,
            'parameters': params,
            'concat': bool(ws.concat),
            'trigger': ETLrun.TRIGGER_API,
            'preview': None,
        })
        task_id = str(async_result.id)
        _store_etl_celery_task_id(ws.pk, request.user.username, task_id)
        logger.info('ETL workflow %s launched through the API by %s', ws.pk, request.user.username)
        body = _status_payload(ws)
        body['task_id'] = task_id
        body['status_url'] = request.build_absolute_uri(reverse('etl_api_workflow_status', args=[ws.pk]))
        return Response(body, status=http.HTTP_202_ACCEPTED)


class WorkflowStatusView(APIView):
    """GET /gvsigonline/etl/api/workflows/<id>/status/ — estado de la última ejecución del proceso."""
    permission_classes = (IsAuthenticated,)

    def get(self, request, id_ws):
        ws, error = _workspace_for_call(request, id_ws)
        if error:
            return error
        return Response(_status_payload(ws))


# ---------------------------------------------------------------------------
# Gestión desde la lista de procesos (sesión de gvSIG Online)
# ---------------------------------------------------------------------------

def _settings_payload(request, ws, token=None):
    run_url = request.build_absolute_uri(reverse('etl_api_workflow_run', args=[ws.pk]))
    return {
        'id': ws.pk,
        'enabled': ws.api_enabled,
        'has_token': bool(ws.api_token_hash),
        'hint': ws.api_token_hint,
        'token_created': ws.api_token_created.isoformat() if ws.api_token_created else None,
        'last_call': ws.api_last_call.isoformat() if ws.api_last_call else None,
        'run_url': run_url,
        'status_url': request.build_absolute_uri(reverse('etl_api_workflow_status', args=[ws.pk])),
        'header': etl_api.TOKEN_HEADER_NAME,
        'min_interval': settings_geoetl.ETL_API_MIN_INTERVAL,
        'parameters': sorted(etl_api.allowed_parameters(ws)),
        'concat': ws.concat,
        # El token en claro solo se devuelve al generarlo
        'token': token,
    }


def _set_token(ws):
    token = etl_api.new_token()
    ws.api_token_hash = etl_api.hash_token(token)
    ws.api_token_hint = etl_api.hint(token)
    ws.api_token_created = timezone.now()
    return token


@login_required()
@staff_required
@require_POST
def etl_api_settings(request):
    """Ver, activar, desactivar, regenerar o revocar el acceso por API de un proceso (solo quien lo edita)."""
    try:
        ws = ETLworkspaces.objects.get(pk=int(request.POST.get('id')))
    except (TypeError, ValueError, ETLworkspaces.DoesNotExist):
        return JsonResponse({'error': 'not found'}, status=404)
    if not ws.can_edit(request):
        return JsonResponse({'error': 'not allowed'}, status=403)

    action = request.POST.get('action') or 'get'
    token = None
    if action == 'enable':
        ws.api_enabled = True
        if not ws.api_token_hash:
            token = _set_token(ws)
    elif action == 'disable':
        ws.api_enabled = False
    elif action == 'regenerate':
        token = _set_token(ws)
    elif action == 'revoke':
        ws.api_token_hash = ''
        ws.api_token_hint = ''
        ws.api_token_created = None
        ws.api_enabled = False
    elif action != 'get':
        return JsonResponse({'error': 'unknown action'}, status=400)
    if action != 'get':
        ws.save(update_fields=['api_enabled', 'api_token_hash', 'api_token_hint', 'api_token_created'])
        logger.info('ETL API of workflow %s: %s by %s', ws.pk, action, request.user.username)
    return JsonResponse(_settings_payload(request, ws, token=token))
