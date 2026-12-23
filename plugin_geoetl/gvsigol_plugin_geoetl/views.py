# -*- coding: utf-8 -*-

'''
    gvSIG Online.
    Copyright (C) 2010-2017 SCOLAB.

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU Affero General Public License as
    published by the Free Software Foundation, either version 3 of the
    License, or (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU Affero General Public License for more details.

    You should have received a copy of the GNU Affero General Public License
    along with this program.  If not, see <http://www.gnu.org/licenses/>.
'''

'''
@author: carlesmarti <carlesmarti@scolab.es>
'''

import logging
from operator import concat
from urllib import response
from django.shortcuts import HttpResponse, render, redirect
from django.urls import reverse

logger = logging.getLogger(__name__)
from django.http import JsonResponse, HttpResponseNotAllowed
from django.contrib.auth.decorators import login_required
from gvsigol_auth.utils import superuser_required, staff_required
from gvsigol_auth import auth_backend
from gvsigol_auth.django_auth import get_user_details
#from gvsigol_auth.auth_backend import get_roles, get_user_details
from django.core import serializers
from django.utils.translation import gettext as _
from django_celery_beat.models import CrontabSchedule, PeriodicTask, IntervalSchedule
from django.db import transaction

from gvsigol import settings
from gvsigol_core import utils as core_utils
from gvsigol_services import utils as services_utils

from .forms import UploadFileForm
from .models import (ETLworkspaces, ETLstatus, EtlWorkspaceEditRole, EtlWorkspaceExecuteRole,
                     EtlWorkspaceEditRestrictedRole, SendEmails, SendEndpoint, ETLPluginSettings,
                     ETLVisualizerSession, ETLVisualizerLayer, enterapi_LastDownload)
from . import etl_cancel


def _ctx(extra=None):
    """Return a base template context that includes FRONTEND_BASE_URL."""
    ctx = {'FRONTEND_BASE_URL': settings.FRONTEND_BASE_URL.rstrip('/')}
    # Pasos en vivo del asistente (el panel solo existe si el asistente está activo)
    ctx['etl_assistant_streaming'] = bool(getattr(settings_geoetl, 'ETL_ASSISTANT_STREAMING', False))
    # Arranque guiado del asistente
    ctx['etl_assistant_next_steps'] = bool(getattr(settings_geoetl, 'ETL_ASSISTANT_NEXT_STEPS', False))
    # Lectura automática de las columnas de las entradas
    ctx['etl_assistant_columns'] = bool(getattr(settings_geoetl, 'ETL_ASSISTANT_COLUMNS', False))
    # Plantillas sugeridas por el asistente (ejemplo «Datos en tiempo real» y tarjeta)
    ctx['etl_assistant_templates'] = bool(getattr(settings_geoetl, 'ETL_ASSISTANT_TEMPLATES', False))
    # Nodos IA del canvas (texto + procesar datos): flag + GeoCopilot
    from .etl_ai import feature_enabled as etl_ai_nodes_feature_enabled
    ctx['etl_ai_nodes_enabled'] = etl_ai_nodes_feature_enabled()
    # Plantilla «Datos en tiempo real»: intervalo esperado solo si el flujo se puede dar de alta
    from django.apps import apps as django_apps
    ctx['etl_realtime_streams'] = django_apps.is_installed('gvsigol_plugin_realtime')
    if extra:
        ctx.update(extra)
    return ctx


def _assistant_enabled(request):
    try:
        from gvsigol_plugin_geoetl.assistant.access import (
            assistant_feature_enabled,
            user_may_use,
        )
        user = request.user
        return assistant_feature_enabled() and user_may_use(
            user.is_authenticated,
            user.is_staff,
            user.is_superuser,
        )
    except Exception:
        logger.exception('etl_assistant: no se pudo comprobar si está activo')
        return False
from gvsigol_services.models import Datastore, Connection
from django.db.models import Q
from django.contrib.auth.models import User
from . import settings as settings_geoetl
from . import etl_tasks
from . import etl_schema
from .tasks import run_canvas_background
from . import etl_history
from . import etl_versions
from .settings import GEOETL_DB
from celery.result import AsyncResult
from django.utils import timezone

import psycopg2
from psycopg2 import sql
from datetime import datetime
import json
import os
from gvsigol_core.public_api.throttling import public_api_throttle

_ETL_CELERY_RUNNING = frozenset({
    'PENDING', 'RECEIVED', 'STARTED', 'RETRY', 'PROCESSING', 'PROGRESS',
})


def _etl_progress_from_task(celery_task_id, db_status=''):
    """Return (progress, status_detail) from Celery AsyncResult.

    DB status wins when the run already finished (important with
    CELERY_TASK_ALWAYS_EAGER, where the worker finishes before the view returns).
    """
    if db_status in ('Success', 'Warning'):
        return 100, ''
    if db_status in ('Error', etl_cancel.CANCELLED):
        return 0, ''
    if not celery_task_id:
        return 0, ''
    try:
        result = AsyncResult(celery_task_id)
        state = result.state
        info = result.info if isinstance(result.info, dict) else {}
        if state == 'SUCCESS':
            return 100, ''
        if state in ('FAILURE', 'REVOKED'):
            return 0, info.get('status') or info.get('error') or ''
        if state in _ETL_CELERY_RUNNING:
            return info.get('progress', 0) or 0, info.get('status') or ''
    except Exception:
        logger.exception('Could not read ETL Celery progress for %s', celery_task_id)
    return 0, ''


def _mark_etl_running(id_ws, username, ws_name=None):
    """Set Running before enqueue so eager/async runs share the same start state."""
    if id_ws:
        ETLstatus.objects.update_or_create(
            id_ws=id_ws,
            defaults={
                'name': ws_name or ('workspace_' + str(id_ws)),
                'message': 'Running',
                'status': 'Running',
                'last_exec': timezone.now(),
                'visualizer_session_id': None,
                'node_counts': None,
            },
        )
    else:
        ETLstatus.objects.update_or_create(
            name='current_canvas.' + username,
            defaults={
                'message': 'Running',
                'status': 'Running',
                'id_ws': None,
                'last_exec': timezone.now(),
                'visualizer_session_id': None,
                'node_counts': None,
            },
        )


def _store_etl_celery_task_id(id_ws, username, task_id):
    """Persist task id without clobbering Success/Error set by an eager task."""
    if not task_id:
        return
    if id_ws:
        qs = ETLstatus.objects.filter(id_ws=id_ws)
    else:
        qs = ETLstatus.objects.filter(name='current_canvas.' + username)
    qs.update(celery_task_id=task_id)


def _heal_etl_status_from_celery(sm):
    """Repair rows left as Running after an eager task already finished."""
    if not sm or sm.status not in ('Running', etl_cancel.STOPPING) or not sm.celery_task_id:
        return sm
    try:
        result = AsyncResult(sm.celery_task_id)
        state = result.state
        if sm.status == etl_cancel.STOPPING:
            # El worker murió antes de poder marcar la parada
            if state in ('SUCCESS', 'FAILURE', 'REVOKED'):
                sm.status = etl_cancel.CANCELLED
                sm.message = etl_cancel.CANCELLED_MESSAGE
                sm.save(update_fields=['status', 'message'])
        elif state == 'SUCCESS':
            sm.status = 'Success'
            if not sm.message or sm.message in ('Running', 'Running again'):
                sm.message = 'Process has been executed successfully'
            sm.save(update_fields=['status', 'message'])
        elif state in ('FAILURE', 'REVOKED'):
            sm.status = 'Error'
            err = result.info
            if isinstance(err, dict):
                err = err.get('error') or err.get('status') or state
            sm.message = str(err) if err else state
            sm.save(update_fields=['status', 'message'])
    except Exception:
        logger.exception('Could not heal ETL status from Celery for %s', sm.celery_task_id)
    return sm


class EtlWorkspaceExists(Exception):
    pass


def get_etl_connections(request):
    """
    Obtiene las conexiones disponibles para el usuario en ETL.
    Superusuarios ven todas, staff solo las que tienen permiso ETL.
    """
    if request.user.is_superuser:
        connections = Connection.objects.all()
        logger.info(f"ETL connections (superuser): count={connections.count()}, types={list(connections.values_list('name', 'type'))}")
    else:
        user_roles = auth_backend.get_roles(request.user)
        all_user_roles = list(user_roles) + [request.user.username]
        logger.info(f"ETL connections filter: user={request.user.username}, roles={all_user_roles}")
        
        # Usar filter con condiciones que apliquen al mismo registro de ConnectionRole
        from gvsigol_services.models import ConnectionRole
        role_ids_with_etl = ConnectionRole.objects.filter(
            role__in=all_user_roles,
            can_use_etl=True
        ).values_list('connection_id', flat=True)
        
        connections = Connection.objects.filter(
            Q(allow_all_etl=True) |
            Q(created_by=request.user.username) |
            Q(id__in=role_ids_with_etl)
        ).distinct()
        logger.info(f"ETL connections found: {list(connections.values_list('name', 'type'))}")
    
    return connections.order_by('name')


def get_etl_connections_list(request):
    """
    Devuelve lista de diccionarios con name y type para el frontend ETL.
    """
    connections = get_etl_connections(request)
    return [{"name": c.name, "type": c.type} for c in connections]


@public_api_throttle()
def get_conf(request):
    if request.method == 'POST':
        response = {
            'etl_url': settings_geoetl.ETL_URL
        }
        return HttpResponse(json.dumps(response, indent=4), content_type='folder/json')

def create_schema(connection_params):

    user = connection_params.get('user')
    schema = connection_params.get('schema')

    connection = psycopg2.connect(user = connection_params["user"], password = connection_params["password"], host = connection_params["host"], port = connection_params["port"], database = connection_params["database"])
    cursor = connection.cursor()

    try:
        create_schema = sql.SQL("CREATE SCHEMA IF NOT EXISTS {schema} AUTHORIZATION {user};").format(
            schema = sql.SQL(schema),
            user = sql.SQL(user)
        )
        cursor.execute(create_schema)

    except Exception as e:
        print("SQL Error", e)
        if e.pgcode == '42710':
            return True
        else:
            return False

    connection.commit()
    connection.close()
    cursor.close()
    return True

@login_required()
@staff_required
def etl_canvas(request):

    #from gvsigol.celery import app as celery_app
    #celery_app.control.purge()

    username = request.user.username

    srs = core_utils.get_supported_crs_array()
    srs_string = json.dumps(srs)

    # Obtener conexiones filtradas por permisos ETL
    dbc_list = get_etl_connections_list(request)
    dbc = json.dumps(dbc_list)  # Convertir a JSON para JavaScript
    logger.info(f"ETL canvas - user={username}, dbc count={len(dbc_list)}, dbc={dbc_list}")

    try:

        from gvsigol_plugin_geocoding.models import Provider
        from gvsigol_plugin_geocoding.settings import GEOCODING_SUPPORTED_TYPES

        # Los nombres de GEOCODING_SUPPORTED_TYPES son gettext_lazy.
        # json.dumps no los serializa y, si falla, el desplegable se queda solo con el ICV fijo.
        # str() vale en Django 2.2 (imagen debian11) y en Django 4. force_str no existe en 2.2.
        type_names = {
            engine_type: str(label)
            for engine_type, label in GEOCODING_SUPPORTED_TYPES
        }
        providers_list = [
            {"type": pr.type, "name": type_names.get(pr.type, pr.type)}
            for pr in Provider.objects.all()
        ]
        providers = json.dumps(providers_list)

    except ImportError:
        providers = json.dumps([])
    except Exception:
        logger.exception('ETL canvas: no se pudieron cargar los motores de geocodificación')
        providers = json.dumps([])

    try:
        lgid = request.GET['lgid']

        instance  = ETLworkspaces.objects.get(id=int(lgid))

        if instance.can_edit(request) or instance.can_edit_restrictedly(request):

            response = {
                'id':lgid,
                'name': instance.name,
                'description': instance.description,
                'workspace': json.dumps(instance.workspace),
                'fm_directory': settings.FILEMANAGER_DIRECTORY + "/",
                'srs': srs_string,
                'dbc': dbc,
                'providers': providers
            }

            if instance.can_edit_restrictedly(request) and not instance.can_edit(request):
                response['editablerestrictedly'] = 'true'

            response['etl_assistant_enabled'] = _assistant_enabled(request)

            try:
                periodicTask = PeriodicTask.objects.get(name = 'gvsigol_plugin_geoetl.'+instance.name+'.'+str(lgid))
            except PeriodicTask.DoesNotExist:
                periodicTask = None

            if periodicTask:
                cronid = periodicTask.crontab_id
                interid = periodicTask.interval_id
                if cronid:
                    crontab = CrontabSchedule.objects.get(id= cronid)
                    response['minute'] = crontab.minute
                    response['hour'] = crontab.hour

                    days_of_week = ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday']
                    try:
                        response['day_of_week'] = days_of_week[int(crontab.day_of_week)]
                    except:
                        response['day_of_week'] = 'all'
                else:
                    interval = IntervalSchedule.objects.get(id= interid)
                    response['every'] = interval.every
                    response['period'] = interval.period

            return render(request, 'etl.html', _ctx(response))

        else:

            return redirect('etl_workspace_list')

    except Exception as e:
        if str(e) == 'ETLworkspaces matching query does not exist.':
            return redirect('etl_workspace_list')
        else:
            # Canvas nuevo sin guardar: limpia solo el estado "current_canvas" del usuario.
            # No tocar estados por id_ws (otras pestañas con workspaces guardados).
            statusModel, created = ETLstatus.objects.get_or_create(
                name='current_canvas.' + username,
                defaults={
                    'message': '',
                    'status': '',
                    'id_ws': None
                }
            )
            if not created:
                statusModel.message = ''
                statusModel.status = ''
                statusModel.id_ws = None
                statusModel.celery_task_id = ''
                statusModel.visualizer_session_id = None
                statusModel.save()
            response = {
                'fm_directory': settings.FILEMANAGER_DIRECTORY + "/",
                'srs': srs_string,
                'dbc': dbc,
                'providers': providers,
                'etl_assistant_enabled': _assistant_enabled(request),
            }
            return render(request, 'etl.html', _ctx(response))

def get_list(request, concat = False, datetime_string = False):
    user = request.user
    if user.is_superuser:
        etl_list = ETLworkspaces.objects.filter(concat=concat)
    elif user.is_staff:
        user_roles = auth_backend.get_roles(request)
        etl_list = (ETLworkspaces.objects.filter(etlworkspaceexecuterole__role__in=user_roles, concat=concat) |
                        ETLworkspaces.objects.filter(etlworkspaceeditrole__role__in=user_roles, concat=concat) |
                        ETLworkspaces.objects.filter(etlworkspaceeditrestrictedrole__role__in=user_roles, concat=concat) |
                        ETLworkspaces.objects.filter(username=user.username, concat=concat)).distinct()
    else:
        etl_list = []
    workspaces = []
    for w in etl_list:
        workspace = {}
        workspace['id'] = w.id
        workspace['name'] = w.name
        workspace['description'] = w.description
        # Usar filter().first() para evitar MultipleObjectsReturned
        status = ETLstatus.objects.filter(id_ws=w.id).first()
        if status and status.last_exec is not None:
            if datetime_string:
                workspace['last_run'] = str(status.last_exec)
            else:
                workspace['last_run'] = status.last_exec
        else:
            workspace['last_run'] = ''
        if concat == True:
            workspace['workspace'] = w.workspace
        workspace['username'] = w.username
        if user.is_superuser or w.username == request.user.username:
            workspace['editable'] = 'true'
            workspace['execute'] = 'true'
        else:
            workspace['editable'] = 'true' if w.can_edit(request) else 'false'
            workspace['editable_restrictedly'] = 'true' if w.can_edit_restrictedly(request) else 'false'
            workspace['execute'] = 'true' if w.can_execute(request) else 'false'

        try:
            periodicTask = PeriodicTask.objects.get(name = 'gvsigol_plugin_geoetl.'+w.name+'.'+str(w.id))
        except PeriodicTask.DoesNotExist:
            periodicTask = None

        if periodicTask:
            cronid = periodicTask.crontab_id
            interid = periodicTask.interval_id
            if cronid:
                crontab = CrontabSchedule.objects.get(id= cronid)
                if crontab.minute != '0':
                    workspace['minute'] = crontab.minute
                else:
                    workspace['minute'] = '00'

                if crontab.hour != '0':
                    workspace['hour'] = crontab.hour
                else:
                    workspace['hour'] = '00'

                days_of_week = ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday']
                try:
                    workspace['day_of_week'] = days_of_week[int(crontab.day_of_week)]
                except:
                    workspace['day_of_week'] = "all"
            else:
                interval = IntervalSchedule.objects.get(id= interid)
                workspace['every'] = interval.every
                workspace['period'] = interval.period
        workspace['periodicity'] = _periodicity_label(workspace)

        workspaces.append(workspace)

    return workspaces


_DAY_LABELS = {'all': 'All days', 'monday': 'Monday', 'tuesday': 'Tuesday', 'wednesday': 'Wednesday',
               'thursday': 'Thursday', 'friday': 'Friday', 'saturday': 'Saturday', 'sunday': 'Sunday'}
_PERIOD_LABELS = {'minutes': 'minutes', 'hours': 'hours', 'days': 'days'}


def _periodicity_label(workspace):
    """Periodicidad legible y traducida para la lista: «Todos los días 03:00», «Cada 2 horas».
    Los textos son los mismos del diálogo de programación (ya traducidos)."""
    if workspace.get('every'):
        period = workspace.get('period') or ''
        return '%s %s %s' % (_('Every'), workspace['every'], _(_PERIOD_LABELS[period]) if period in _PERIOD_LABELS else period)
    day = workspace.get('day_of_week')
    if day:
        label = _(_DAY_LABELS[day]) if day in _DAY_LABELS else day
        return '%s %s:%s' % (label, str(workspace.get('hour', '00')).zfill(2), str(workspace.get('minute', '00')).zfill(2))
    return ''


@login_required()
@staff_required
def permissons_tab(request, id_wks):

    all_roles=auth_backend.get_all_roles_details(request)

    if (id_wks !=0 and id_wks is not None):
        ws = ETLworkspaces.objects.get(id=id_wks)

        editing_role=[]
        execution_role=[]
        editing_restricted_role=[]

        if ws.can_edit(request):

            role_edit_wks = EtlWorkspaceEditRole.objects.filter(etl_ws=id_wks)
            for b in role_edit_wks:
                editing_role.append(b.role)

        if ws.can_execute(request):

            role_execute_wks = EtlWorkspaceExecuteRole.objects.filter(etl_ws=id_wks)
            for b in role_execute_wks:
                execution_role.append(b.role)

        if ws.can_edit_restrictedly(request):

            role_edit_restrictedly_wks = EtlWorkspaceEditRestrictedRole.objects.filter(etl_ws=id_wks)
            for b in role_edit_restrictedly_wks:
                editing_restricted_role.append(b.role)
    else:
        editing_role = []
        execution_role = []
        editing_restricted_role = []

    response = {
            'groups': all_roles,
            'editing_role' : editing_role,
            'execution_role' : execution_role,
            'editing_restricted_role' : editing_restricted_role
            }

    if id_wks != 0 and id_wks is not None:
        if ws.can_edit_restrictedly(request) and not ws.can_edit(request):
            response['editablerestrictedly'] = 'true'

    return render(request,  "geoetl_workspaces_permissions.html", response)


@login_required()
@staff_required
def etl_workspace_list(request):

    create_schema(GEOETL_DB)

    tab = (request.GET.get('tab') or 'workflows').strip().lower()
    if tab not in ('workflows', 'concat'):
        tab = 'workflows'

    response = {
        'workspaces': get_list(request),
        'concat_workspaces': get_list(request, True),
        'active_tab': tab,
        'fm_directory': settings.FILEMANAGER_DIRECTORY + "/",
    }

    return render(request, 'dashboard_geoetl_workspaces_list.html', _ctx(response))

@login_required()
@staff_required
def etl_concat_workspaces(request):
    """Compatibilidad: la lista concatenada vive ahora en etl_workspace_list (pestaña concat)."""
    return redirect(reverse('etl_workspace_list') + '?tab=concat')

def _initial_last_run_at():
    """
    Última ejecución con la que nace una tarea periódica: el momento en que se programa.

    Si se deja vacía, django-celery-beat toma «ahora» cada vez que reconstruye sus entradas (cada vez
    que cambia cualquier tarea periódica) y no lo guarda. Cuando otra tarea cambia la programación más
    a menudo que el intervalo (p. ej. cada minuto), un proceso «cada 5 minutos» no vence nunca.
    Guardándola, la primera ejecución llega a los N minutos de programarlo.
    """
    return timezone.now()


@transaction.atomic
def save_periodic_workspace(request, workspace):

    day = request.POST.get('day')
    num_program = request.POST.get('interval')
    unit_program = request.POST.get('unit')

    try:
        jsonCanvas = json.loads(request.POST['workspace'])
    except:
        jsonCanvas = json.loads(workspace.workspace)

    if workspace.parameters:
        params = json.loads(workspace.parameters)
    else:
        params = None

    if workspace.concat:
        concat = workspace.concat
    else:
        concat = False

    my_task_name = 'gvsigol_plugin_geoetl.'+workspace.name+'.'+str(workspace.id)

    if day == 'every':
        if unit_program in (None, '', 'empty'):
            raise ValueError(_('A time unit (minutes, hours or days) is required.'))
        try:
            num_program = int(str(num_program).strip())
        except (TypeError, ValueError):
            raise ValueError(_('A valid interval number is required (integer greater than or equal to 1).'))
        if num_program < 1:
            raise ValueError(_('The interval number must be at least 1.'))

        if unit_program == 'minutes':
            unit_period = IntervalSchedule.MINUTES
        elif unit_program == 'days':
            unit_period = IntervalSchedule.DAYS
        elif unit_program == 'hours':
            unit_period = IntervalSchedule.HOURS

        schedule, created = IntervalSchedule.objects.get_or_create(
            every = num_program,
            period=unit_period,
        )

        PeriodicTask.objects.create(
            interval=schedule,
            name=my_task_name,
            kwargs=json.dumps({'jsonCanvas': jsonCanvas, 'id_ws': workspace.id, 'username': request.POST['username'], 'parameters': params, 'concat': concat}),
            task='gvsigol_plugin_geoetl.tasks.run_canvas_background',
            last_run_at=_initial_last_run_at(),
        )
    else:

        time_str = (request.POST.get('time') or '').strip()
        if not time_str:
            raise ValueError(_('A time of day is required for scheduled execution (HH:mm:ss).'))
        time = datetime.strptime(time_str, '%H:%M:%S').time()

        days_of_week = ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday']

        day_of_week = '*'
        for i in range(0, len(days_of_week)):
            if day == days_of_week[i]:
                day_of_week = str(i)

        schedule, _ = CrontabSchedule.objects.get_or_create(
            minute=time.minute,
            hour=time.hour,
            day_of_week = day_of_week,
            day_of_month='*',
            month_of_year='*'
        )
        PeriodicTask.objects.create(
            crontab=schedule,
            name=my_task_name,
            kwargs=json.dumps({'jsonCanvas': jsonCanvas, 'id_ws': workspace.id, 'username': request.POST['username'], 'parameters': params, 'concat': concat}),
            task='gvsigol_plugin_geoetl.tasks.run_canvas_background',
            last_run_at=_initial_last_run_at(),
        )

    # Crear o actualizar el status del workspace (evitar duplicados).
    # No resetear message/status/last_exec al reconfigurar la periodicidad.
    statusModel, created = ETLstatus.objects.get_or_create(
        id_ws=workspace.id,
        defaults={
            'name': workspace.name,
            'message': '',
            'status': ''
        }
    )
    if not created and statusModel.name != workspace.name:
        statusModel.name = workspace.name
        statusModel.save(update_fields=['name'])


@transaction.atomic
def cleanup_orphan_canvas_tasks():
    """
    Limpia tareas huérfanas del tipo run_canvas_background que no corresponden
    a ningún workspace existente. Solo toca tareas con task='gvsigol_plugin_geoetl.tasks.run_canvas_background'
    """
    print("=== EJECUTANDO CLEANUP DE TAREAS HUÉRFANAS ===")
    # Obtener solo las tareas de canvas background del plugin geoetl
    canvas_tasks = PeriodicTask.objects.filter(
        task='gvsigol_plugin_geoetl.tasks.run_canvas_background'
    )
    
    # Obtener todos los IDs de workspaces existentes
    existing_workspace_ids = set(ETLworkspaces.objects.values_list('id', flat=True))
    
    orphaned_schedules_to_cleanup = {
        'interval_ids': set(),
        'crontab_ids': set()
    }
    
    tasks_cleaned = 0
    
    for task in canvas_tasks:
        # Extraer el ID del workspace del nombre de la tarea
        # Formato esperado: 'gvsigol_plugin_geoetl.{nombre}.{id}'
        try:
            task_name_parts = task.name.split('.')
            if len(task_name_parts) >= 3 and task_name_parts[0] == 'gvsigol_plugin_geoetl':
                workspace_id = int(task_name_parts[-1])  # El último elemento debería ser el ID
                
                # Si el workspace no existe, esta tarea es huérfana
                if workspace_id not in existing_workspace_ids:
                    print(f"Limpiando tarea huérfana: {task.name} (workspace_id: {workspace_id})")
                    
                    # Guardar los IDs de schedules para limpiar después
                    if task.interval_id:
                        orphaned_schedules_to_cleanup['interval_ids'].add(task.interval_id)
                    if task.crontab_id:
                        orphaned_schedules_to_cleanup['crontab_ids'].add(task.crontab_id)
                    
                    # Eliminar la tarea huérfana
                    task.delete()
                    tasks_cleaned += 1
                    
        except (ValueError, IndexError) as e:
            # Si no se puede extraer el ID o hay error de formato, continuar
            print(f"Advertencia: No se pudo procesar el nombre de tarea {task.name}: {e}")
            continue
    
    # Limpiar schedules huérfanos solo si no están siendo usados por otras tareas
    intervals_cleaned = 0
    crontabs_cleaned = 0
    
    for interval_id in orphaned_schedules_to_cleanup['interval_ids']:
        # Verificar que no hay otras tareas usando este interval
        if not PeriodicTask.objects.filter(interval_id=interval_id).exists():
            try:
                IntervalSchedule.objects.get(id=interval_id).delete()
                intervals_cleaned += 1
            except IntervalSchedule.DoesNotExist:
                pass
    
    for crontab_id in orphaned_schedules_to_cleanup['crontab_ids']:
        # Verificar que no hay otras tareas usando este crontab
        if not PeriodicTask.objects.filter(crontab_id=crontab_id).exists():
            try:
                CrontabSchedule.objects.get(id=crontab_id).delete()
                crontabs_cleaned += 1
            except CrontabSchedule.DoesNotExist:
                pass
    
    if tasks_cleaned > 0 or intervals_cleaned > 0 or crontabs_cleaned > 0:
        print(f"Cleanup completado: {tasks_cleaned} tareas, {intervals_cleaned} intervalos, {crontabs_cleaned} crontabs eliminados")

@transaction.atomic
def delete_periodic_workspace(workspace):

    try:
        periodicTask = PeriodicTask.objects.get(name = 'gvsigol_plugin_geoetl.'+workspace.name+'.'+str(workspace.id))
    except PeriodicTask.DoesNotExist:
        periodicTask = None

    if periodicTask:
        cronid = periodicTask.crontab_id
        interid = periodicTask.interval_id

        periodicTask.delete()

        if interid:

            try:
                intervalTasks = PeriodicTask.objects.filter(interval_id=interid).first()
            except Exception as e:
                print(f"Error checking interval tasks: {e}")
                intervalTasks = None

            if not intervalTasks:

                intervalSchedule = IntervalSchedule.objects.get(id = interid)
                intervalSchedule.delete()
        else:
            try:
                cronTasks = PeriodicTask.objects.filter(crontab_id=cronid).first()
            except Exception as e:
                print(f"Error checking crontab tasks: {e}")
                cronTasks = None

            if not cronTasks:

                crontabSchedule = CrontabSchedule.objects.get(id = cronid)
                crontabSchedule.delete()

    try:
        send_email  = SendEmails.objects.get(etl_ws = workspace.id)
        send_email.delete()
    except SendEmails.DoesNotExist:
        pass
    
    try:
        send_endpoint  = SendEndpoint.objects.get(etl_ws = workspace.id)
        send_endpoint.delete()
    except:
        pass

def name_user_exists(id, name, user):
    workspaces = ETLworkspaces.objects.filter(name=name, username=user)
    for w in workspaces:
        if id != w.id:
            return True
    return False


@transaction.atomic
def _etl_workspace_update(instance, request, name, description, workspace, params, concat, periodic_task, set_superuser=False):
    if request.user.is_superuser and set_superuser:
        username = request.user.username
    else:
        # Un proceso nuevo es de quien lo crea. Con Django 4 no se pueden consultar los roles de un proceso sin
        # guardar (ValueError), así que solo se mira el permiso restringido de los que ya existen.
        if instance.pk is not None and (instance.username is None or instance.can_edit_restrictedly(request)):
            username = instance.username
        else:
            username = request.user.username
    if name_user_exists(instance.id, name, username):
        raise EtlWorkspaceExists

    # Versiones: si el proceso aún no tiene ninguna, lo guardado hasta ahora queda como versión inicial
    if instance.pk is not None:
        etl_versions.safe_baseline(instance)

    instance.username = username
    instance.name = name
    instance.description = description
    instance.parameters = params
    instance.workspace = workspace
    instance.concat = concat
    instance.save()

    etl_versions.safe_record(instance, request.user.username)

    if instance.id is not None:
        delete_periodic_workspace(instance)

    if periodic_task == 'true':
        save_periodic_workspace(request, instance)

    edit_roles = json.loads(request.POST.get('editRoles', '[]'))
    EtlWorkspaceEditRole.objects.filter(etl_ws=instance.id).delete()
    for rol in edit_roles:
        try:
            wsRole = EtlWorkspaceEditRole.objects.get(etl_ws_id=instance.id, role=rol)
        except:
            wsRole = EtlWorkspaceEditRole()
            wsRole.etl_ws = instance
            wsRole.role = rol
            wsRole.save()
    execute_roles = json.loads(request.POST.get('executeRoles', '[]'))
    EtlWorkspaceExecuteRole.objects.filter(etl_ws=instance.id).delete()
    for rol in execute_roles:
        try:
            ws_role = EtlWorkspaceExecuteRole.objects.get(etl_ws_id=instance.id, role=rol)
        except:
            ws_role = EtlWorkspaceExecuteRole()
            ws_role.etl_ws = instance
            ws_role.role = rol
            ws_role.save()

    editing_restricted_roles = json.loads(request.POST.get('restrictedEditRoles', '[]'))
    EtlWorkspaceEditRestrictedRole.objects.filter(etl_ws=instance.id).delete()
    for rol in editing_restricted_roles:
        try:
            ws_role = EtlWorkspaceEditRestrictedRole.objects.get(etl_ws_id=instance.id, role=rol)
        except:
            ws_role = EtlWorkspaceEditRestrictedRole()
            ws_role.etl_ws = instance
            ws_role.role = rol
            ws_role.save()


@login_required()
@staff_required
def changeInputsAndOutputs(request):
    
    id = int(request.POST.get('id'))
    ws = ETLworkspaces.objects.get(id = id)
    wks_saved = json.loads(ws.workspace)
    wks_to_save = json.loads(request.POST.get('workspace'))

    workspace = []

    inout_to_save = []
    con_to_save = []

    inout_saved = []


    for item in wks_to_save:
        if item['type'].startswith('input_') or item['type'].startswith('output_') or item['type'] == 'trans_ExecuteSQL':
            inout_to_save.append(item)
        elif item['type'] != 'draw2d.Connection':
            workspace.append(item)
        else:
            con_to_save.append(item)

    for item in wks_saved:
        if item['type'].startswith('input_') or item['type'].startswith('output_') or item['type'] == 'trans_ExecuteSQL':
            workspace.append(item)
            inout_saved.append(item)

    for i in inout_to_save:
        #id_to_depr = i['id']
        for io in inout_saved:
            if i['type'] == io['type'] and i['entities'][0]['parameters'] == io['entities'][0]['parameters']:
                id_to_keep = io['id']
                id_port_to_keep = io['ports'][0]['name']
                break

        for c in con_to_save:
            if c['source']['node'] == i['id']:
                c['source']['node'] = id_to_keep
                c['source']['port'] = id_port_to_keep

            elif c['target']['node'] == i['id']:
                c['target']['node'] = id_to_keep
                c['target']['port'] = id_port_to_keep


    for con in con_to_save:
        workspace.append(con)

    return json.dumps(workspace)



@login_required()
@staff_required
def etl_workspace_update(request):
    if request.method == 'POST':
        name = request.POST.get('name')
        description = request.POST.get('description')
        workspace = request.POST.get('workspace')
        periodic_task = request.POST.get('checked')
        set_superuser = request.POST.get('superuser')
        
        try:
            id = int(request.POST.get('id'))
            ws = ETLworkspaces.objects.get(id = id)
            if not ws.can_edit(request) and not ws.can_edit_restrictedly(request):
                return HttpResponse(json.dumps({'status': 'not allowed'}, indent=4), content_type='folder/json')

            if not ws.can_edit(request) and ws.can_edit_restrictedly(request):
                workspace = changeInputsAndOutputs(request)

            params = ws.parameters
        except Exception as e:
            print(str(e))
            ws = ETLworkspaces()
            params = None
        try:
            if workspace:
                pass
            else:
                workspace = ws.workspace
            _etl_workspace_update(ws, request, name, description, workspace, params, False, periodic_task, set_superuser)
            # Ejecutar cleanup de tareas huérfanas después de la actualización
            cleanup_orphan_canvas_tasks()
        except EtlWorkspaceExists:
            response = {
                'exists': 'true',
            }
            return HttpResponse(json.dumps(response, indent=4), content_type='folder/json')
        except ValueError as e:
            return HttpResponse(
                json.dumps({'error': str(e)}),
                status=400,
                content_type='application/json',
            )

        response = {
            'workspaces': get_list(request)
        }

        return render(request, 'dashboard_geoetl_workspaces_list.html', _ctx(response))

@login_required()
@staff_required
def etl_workspaces_roles(request):


    response = {
        'roles': auth_backend.get_all_roles_details(request)
    }

    return HttpResponse(json.dumps(response), content_type="application/json")

@login_required()
@staff_required
@transaction.atomic
def etl_workspace_delete(request):

    if request.method == 'POST':
        lgid = request.POST['lgid']
        instance  = ETLworkspaces.objects.get(id=int(lgid))
        if instance.can_edit(request):
            delete_periodic_workspace(instance)
            ETLstatus.objects.filter(id_ws=instance.id).delete()
            instance.delete()
            # Ejecutar cleanup de tareas huérfanas después de la eliminación
            cleanup_orphan_canvas_tasks()

    response = {}
    return render(request, 'dashboard_geoetl_workspaces_list.html', _ctx(response))


@login_required()
@staff_required
def etl_workspace_add(request):
    return etl_workspace_update(request)

@login_required()
@staff_required
def etl_current_canvas_status(request):
    # Estado del workspace abierto (id_ws) o, si es canvas sin guardar, current_canvas.user
    id_ws = (request.POST.get('id_ws') or '').strip()
    statusModel = None
    if id_ws:
        try:
            statusModel = ETLstatus.objects.filter(id_ws=int(id_ws)).first()
        except (TypeError, ValueError):
            statusModel = None
    if statusModel is None and not id_ws:
        statusModel = ETLstatus.objects.filter(
            name='current_canvas.' + request.POST.get('username', '')
        ).first()

    if statusModel:
        statusModel = _heal_etl_status_from_celery(statusModel)
        progress, detail = _etl_progress_from_task(statusModel.celery_task_id, statusModel.status)
        message = detail or statusModel.message
        response = {
            'status': statusModel.status,
            'message': message,
            'progress': progress,
            'task_id': statusModel.celery_task_id or '',
            'visualizer_session_id': str(statusModel.visualizer_session_id) if statusModel.visualizer_session_id else None,
            'node_counts': statusModel.node_counts,
        }
        response['last_end'], response['duration'] = _etl_run_end(statusModel)
    else:
        response = {
            'status': '',
            'message': '',
            'progress': 0,
            'task_id': '',
            'visualizer_session_id': None,
            'last_end': None,
            'duration': None,
            'node_counts': None,
        }

    return HttpResponse(json.dumps(response, indent=4), content_type='application/json')

def _etl_run_end(sm):
    """Fin de la última ejecución y lo que duró en segundos; (None, None) si sigue en marcha o no consta."""
    if sm.status not in ETLstatus.FINISHED_STATUSES or not sm.last_end:
        return None, None
    duration = None
    if sm.last_exec and sm.last_end >= sm.last_exec:
        duration = int(round((sm.last_end - sm.last_exec).total_seconds()))
    return sm.last_end.isoformat(), duration


@login_required()
@staff_required
def etl_list_canvas_status(request):

    statusModel  = ETLstatus.objects.all()

    workspaces = []

    for sm in statusModel:
        if not sm.name.startswith('current_canvas'):
            sm = _heal_etl_status_from_celery(sm)
            progress, detail = _etl_progress_from_task(sm.celery_task_id, sm.status)
            workspace = {}
            workspace['id_ws'] = sm.id_ws
            workspace['status'] = sm.status
            workspace['message'] = detail or sm.message
            workspace['progress'] = progress
            workspace['task_id'] = sm.celery_task_id or ''
            workspace['last_exec'] = sm.last_exec.isoformat() if sm.last_exec else None
            workspace['last_end'], workspace['duration'] = _etl_run_end(sm)
            workspace['visualizer_session_id'] = str(sm.visualizer_session_id) if sm.visualizer_session_id else None
            workspaces.append(workspace)

    response = {
        'workspaces': workspaces
    }


    return HttpResponse(json.dumps(response, indent=4), content_type='application/json')


@login_required()
@staff_required
def etl_run_history_page(request):
    """Página del historial de ejecuciones (los datos los pide a etl_run_history)."""
    return render(request, 'dashboard_geoetl_run_history.html', _ctx({
        'history_keep': settings_geoetl.ETL_RUN_HISTORY_KEEP,
    }))


@login_required()
@staff_required
def etl_run_history(request):
    """Últimas ejecuciones de los procesos que ve el usuario (y de su canvas sin guardar)."""
    visible = {w['id']: w['name'] for w in get_list(request) + get_list(request, True)}
    runs = etl_history.runs_for(request.user, visible.keys())
    return JsonResponse({
        'runs': [etl_history.as_dict(r, visible) for r in runs],
        'keep': settings_geoetl.ETL_RUN_HISTORY_KEEP,
    })


_TYPE_LABELS = None


def _node_type_labels():
    """Nombre de cada tipo de nodo como en la paleta del editor (traducido al idioma de la petición)."""
    global _TYPE_LABELS
    if _TYPE_LABELS is None:
        try:
            from .assistant.shapes import palette_labels
            _TYPE_LABELS = palette_labels()
        except Exception:
            logger.exception('ETL versions: could not read the node palette')
            _TYPE_LABELS = {}
    return {k: _(v) for k, v in _TYPE_LABELS.items()}


def _versioned_workspace(request, id_ws, restore=False):
    """El proceso, si el usuario puede ver sus versiones (o restaurarlas). None si no."""
    ws = ETLworkspaces.objects.filter(pk=id_ws, concat=False).first()
    if ws is None:
        return None
    if restore:
        return ws if ws.can_edit(request) else None
    return ws if (ws.can_edit(request) or ws.can_edit_restrictedly(request)) else None


@login_required()
@staff_required
def etl_versions_page(request, id_ws):
    """Página de versiones de un proceso (los datos los pide a etl_versions_list)."""
    ws = _versioned_workspace(request, id_ws)
    if ws is None:
        return redirect('etl_workspace_list')
    etl_versions.safe_baseline(ws)
    return render(request, 'dashboard_geoetl_versions.html', _ctx({
        'ws_id': ws.pk,
        'ws_name': ws.name,
        'can_restore': ws.can_edit(request),
        'versions_keep': settings_geoetl.ETL_WORKSPACE_VERSIONS_KEEP,
    }))


@login_required()
@staff_required
def etl_versions_list(request, id_ws):
    """Versiones del proceso, de la más reciente a la más antigua, con un resumen de lo que cambió cada una."""
    ws = _versioned_workspace(request, id_ws)
    if ws is None:
        return JsonResponse({'error': 'not allowed'}, status=403)
    from .models import ETLworkspaceVersion
    versions = list(ETLworkspaceVersion.objects.filter(etl_ws=ws).order_by('-number'))
    items = []
    for i, version in enumerate(versions):
        item = etl_versions.as_dict(version)
        older = versions[i + 1] if i + 1 < len(versions) else None
        item['previous'] = older.number if older else None
        item['summary'] = etl_versions.summary(etl_versions.diff(older.workspace, version.workspace)) if older else None
        items.append(item)
    return JsonResponse({
        'versions': items,
        'keep': settings_geoetl.ETL_WORKSPACE_VERSIONS_KEEP,
        'can_restore': ws.can_edit(request),
    })


@login_required()
@staff_required
def etl_versions_diff(request, id_ws):
    """Qué ha cambiado de la versión `from` a la versión `to`."""
    ws = _versioned_workspace(request, id_ws)
    if ws is None:
        return JsonResponse({'error': 'not allowed'}, status=403)
    from .models import ETLworkspaceVersion
    try:
        old = ETLworkspaceVersion.objects.get(etl_ws=ws, number=int(request.GET.get('from')))
        new = ETLworkspaceVersion.objects.get(etl_ws=ws, number=int(request.GET.get('to')))
    except (TypeError, ValueError, ETLworkspaceVersion.DoesNotExist):
        return JsonResponse({'error': 'version not found'}, status=404)
    return JsonResponse({
        'from': etl_versions.as_dict(old),
        'to': etl_versions.as_dict(new),
        'changes': etl_versions.diff(old.workspace, new.workspace, labels=_node_type_labels()),
    })


@login_required()
@staff_required
def etl_versions_restore(request, id_ws):
    """Restaura una versión: crea otra nueva con su contenido. No borra nada."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    ws = _versioned_workspace(request, id_ws, restore=True)
    if ws is None:
        return JsonResponse({'error': 'not allowed'}, status=403)
    from .models import ETLworkspaceVersion
    try:
        version = ETLworkspaceVersion.objects.get(etl_ws=ws, number=int(request.POST.get('number')))
    except (TypeError, ValueError, ETLworkspaceVersion.DoesNotExist):
        return JsonResponse({'error': 'version not found'}, status=404)
    status_row = ETLstatus.objects.filter(id_ws=ws.pk).first()
    if status_row is not None and status_row.status in ('Running', etl_cancel.STOPPING):
        return JsonResponse({'error': 'running'}, status=409)
    new = etl_versions.restore(ws, version, request.user.username)
    logger.info('ETL workspace %s: version %s restored as %s by %s', ws.pk, version.number, new.number,
                request.user.username)
    return JsonResponse({'restored': version.number, 'version': etl_versions.as_dict(new)})


@login_required()
@staff_required
def etl_versions_download(request, id_ws, number):
    """JSON de una versión, como «Descargar proceso»."""
    ws = _versioned_workspace(request, id_ws)
    if ws is None:
        return JsonResponse({'error': 'not allowed'}, status=403)
    from .models import ETLworkspaceVersion
    version = ETLworkspaceVersion.objects.filter(etl_ws=ws, number=number).first()
    if version is None:
        return JsonResponse({'error': 'version not found'}, status=404)
    response = HttpResponse(version.workspace, content_type='application/json')
    filename = '%s_v%s.json' % (_re_safe_name(ws.name), version.number)
    response['Content-Disposition'] = 'attachment; filename="%s"' % filename
    return response


def _re_safe_name(name):
    import re
    return re.sub(r'[^0-9A-Za-z_-]+', '_', name or 'workflow').strip('_') or 'workflow'


@login_required()
@staff_required
def etl_task_status(request, task_id):
    """Celery task status for ETL runs (vinya-style progress polling)."""
    result = AsyncResult(task_id)
    state = result.state
    response = {
        'task_id': task_id,
        'state': state,
        'progress': 0,
        'status': '',
    }
    info = result.info if isinstance(result.info, dict) else {}
    if state in _ETL_CELERY_RUNNING:
        response['progress'] = info.get('progress', 0) or 0
        response['status'] = info.get('status') or 'Running'
    elif state == 'SUCCESS':
        response['progress'] = 100
        response['status'] = 'Success'
        response['result'] = result.result if not isinstance(result.result, Exception) else None
    elif state in ('FAILURE', 'REVOKED'):
        response['status'] = 'Error'
        response['error'] = str(result.info) if result.info else state
    return HttpResponse(json.dumps(response), content_type='application/json')


@login_required()
@staff_required
def etl_stop_canvas(request):
    """Detiene la ejecución en marcha del workspace (id_ws) o del canvas sin guardar del usuario."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    id_ws = (request.POST.get('id_ws') or '').strip()
    if id_ws:
        try:
            ws = ETLworkspaces.objects.get(id=int(id_ws))
        except (TypeError, ValueError, ETLworkspaces.DoesNotExist):
            return JsonResponse({'stopped': False, 'error': _('Workspace not found')}, status=404)
        if not (ws.can_execute(request) or ws.can_edit(request) or ws.can_edit_restrictedly(request)):
            return JsonResponse({'stopped': False, 'error': _('Permission denied')}, status=403)
        sm = ETLstatus.objects.filter(id_ws=ws.id).first()
    else:
        sm = ETLstatus.objects.filter(name='current_canvas.' + request.user.username).first()

    if not sm:
        return JsonResponse({'stopped': False, 'status': ''})
    try:
        stopped = etl_cancel.request_stop(sm)
    except Exception:
        logger.exception('Could not stop ETL run %s', sm.pk)
        return JsonResponse({'stopped': False, 'error': _('Could not stop the process')}, status=500)
    sm.refresh_from_db(fields=['status'])
    return JsonResponse({'stopped': stopped, 'status': sm.status})


def _ai_action_normalize_input_schemas(payload, etl_ai_action, inputs_count=None, require_columns=False):
    """
    Normaliza input_schemas. Si no hay bloques, crea stubs vacíos (inputs_count).
    require_columns=True exige al menos una columna con nombre (p. ej. dry-run de esquema).
    """
    input_schemas = payload.get('input_schemas') or []
    if not isinstance(input_schemas, list):
        input_schemas = []
    try:
        target = int(inputs_count) if inputs_count is not None else len(input_schemas) or 1
    except (TypeError, ValueError):
        target = len(input_schemas) or 1
    target = max(1, min(etl_ai_action.MAX_INPUTS, target))

    normalized_inputs = []
    for block in input_schemas:
        if isinstance(block, dict) and 'columns' in block:
            normalized_inputs.append(block.get('columns') or [])
        elif isinstance(block, list):
            normalized_inputs.append(block)
        else:
            raise ValueError(_('Each input schema must be a column list.'))
    while len(normalized_inputs) < target:
        normalized_inputs.append([])
    normalized_inputs = normalized_inputs[:target]
    if len(normalized_inputs) > etl_ai_action.MAX_INPUTS:
        raise ValueError(_('At most %s inputs.') % etl_ai_action.MAX_INPUTS)
    if require_columns and not etl_ai_action.input_schemas_have_columns(normalized_inputs):
        raise ValueError(_('Connect at least one input and declare its columns.'))
    return normalized_inputs


@login_required()
@staff_required
def etl_ai_action_generate(request):
    """Compila instrucción NL + contrato E/S a un SELECT/WITH revisable."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    from . import etl_ai_action
    if not etl_ai_action.feature_enabled():
        return JsonResponse({'error': _('AI nodes are disabled in this installation.')}, status=403)
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (TypeError, ValueError, UnicodeDecodeError):
        return JsonResponse({'error': _('Invalid JSON')}, status=400)
    try:
        instruction = (payload.get('instruction') or '').strip()
        if not instruction:
            raise ValueError(_('Indicate the natural-language instruction.'))
        try:
            declared_inputs = int(payload.get('inputs_count') or 1)
        except (TypeError, ValueError):
            declared_inputs = 1
        try:
            declared_outputs = int(payload.get('outputs_count') or 1)
        except (TypeError, ValueError):
            declared_outputs = 1
        from_in = etl_ai_action.parse_inputs_from_instruction(instruction)
        inputs_count = from_in or max(1, min(etl_ai_action.MAX_INPUTS, declared_inputs))
        from_out = etl_ai_action.parse_outputs_from_instruction(instruction)
        # from_out==1 suele ser un join simple: no bajar un outputs_count ya declarado > 1
        if from_out >= 2:
            outputs_count = from_out
        elif from_out == 1 and declared_outputs <= 1:
            outputs_count = 1
        else:
            outputs_count = etl_ai_action.infer_outputs_count(instruction, declared_outputs)
        # Pistas opcionales; sin columnas de entrada el esquema puede quedar vacío
        raw_schemas = payload.get('output_schemas')
        if raw_schemas in (None, ''):
            raw_schemas = payload.get('output_schema')
        output_schemas = etl_ai_action.parse_output_schemas(
            raw_schemas, outputs_count, allow_empty=True
        )
        normalized_inputs = _ai_action_normalize_input_schemas(
            payload, etl_ai_action, inputs_count=inputs_count, require_columns=False
        )
        sql_result, schema_result = etl_ai_action.generate_sql(
            instruction, normalized_inputs,
            output_schema=output_schemas[0] if output_schemas else [],
            outputs_count=outputs_count,
            output_schemas=output_schemas,
        )
        if outputs_count > 1:
            sqls = sql_result if isinstance(sql_result, list) else [sql_result]
            schemas = schema_result if (
                isinstance(schema_result, list)
                and schema_result
                and isinstance(schema_result[0], list)
            ) else [schema_result]
            return JsonResponse({
                'sql': sqls[0] if sqls else '',
                'sqls': sqls,
                'inputs_count': len(normalized_inputs),
                'outputs_count': outputs_count,
                'output_schema': schemas[0] if schemas else [],
                'output_schemas': schemas,
            })
        return JsonResponse({
            'sql': sql_result,
            'sqls': [sql_result],
            'inputs_count': len(normalized_inputs),
            'outputs_count': 1,
            'output_schema': schema_result or [],
            'output_schemas': [schema_result or []],
        })
    except ValueError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    except Exception:
        logger.exception('etl_ai_action_generate failed')
        return JsonResponse({'error': _('Could not generate the SQL.')}, status=500)


@login_required()
@staff_required
def etl_ai_action_suggest_schema(request):
    """Infiere columnas de salida a partir del SQL (dry-run contra esquemas de entrada)."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    from . import etl_ai_action
    if not etl_ai_action.feature_enabled():
        return JsonResponse({'error': _('AI nodes are disabled in this installation.')}, status=403)
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (TypeError, ValueError, UnicodeDecodeError):
        return JsonResponse({'error': _('Invalid JSON')}, status=400)
    try:
        sql_text = (payload.get('sql') or '').strip()
        if not sql_text:
            raise ValueError(_('Paste or generate the SQL first.'))
        normalized_inputs = _ai_action_normalize_input_schemas(
            payload, etl_ai_action, require_columns=True
        )
        columns = etl_ai_action.suggest_schema_from_sql(sql_text, normalized_inputs)
        return JsonResponse({'output_schema': columns})
    except ValueError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    except Exception:
        logger.exception('etl_ai_action_suggest_schema failed')
        return JsonResponse({'error': _('Could not suggest the output schema.')}, status=500)


@login_required()
@staff_required
def etl_ai_action_suggest_from_instruction(request):
    """Sugiere entradas/salidas (y esquemas si hay columnas) a partir de la instrucción."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    from . import etl_ai_action
    if not etl_ai_action.feature_enabled():
        return JsonResponse({'error': _('AI nodes are disabled in this installation.')}, status=403)
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (TypeError, ValueError, UnicodeDecodeError):
        return JsonResponse({'error': _('Invalid JSON')}, status=400)
    try:
        instruction = (payload.get('instruction') or '').strip()
        if not instruction:
            raise ValueError(_('Indicate the natural-language instruction.'))
        want_schemas = bool(payload.get('suggest_schemas', True))
        try:
            declared_in = int(payload.get('inputs_count') or 1)
        except (TypeError, ValueError):
            declared_in = 1
        try:
            declared_out = int(payload.get('outputs_count') or 1)
        except (TypeError, ValueError):
            declared_out = 1
        declared_in = max(1, min(etl_ai_action.MAX_INPUTS, declared_in))
        declared_out = max(1, min(etl_ai_action.MAX_OUTPUTS, declared_out))

        from_in = etl_ai_action.parse_inputs_from_instruction(instruction)
        from_out = etl_ai_action.parse_outputs_from_instruction(instruction)
        inputs_count = from_in or declared_in
        outputs_count = from_out or declared_out

        result = {
            'inputs_count': inputs_count,
            'outputs_count': outputs_count,
            'schemas_suggested': False,
        }

        if not want_schemas:
            return JsonResponse(result)

        # Esquemas solo si ya hay columnas de entrada; sin ellas igual devolvemos puertos
        normalized_inputs = _ai_action_normalize_input_schemas(
            payload, etl_ai_action, inputs_count=inputs_count, require_columns=False
        )
        if not etl_ai_action.input_schemas_have_columns(normalized_inputs):
            return JsonResponse(result)

        try:
            outputs_count, schemas = etl_ai_action.suggest_schemas_from_instruction(
                instruction,
                normalized_inputs,
                outputs_count=outputs_count,
            )
            result['outputs_count'] = outputs_count
            result['output_schemas'] = schemas
            result['output_schema'] = schemas[0] if schemas else []
            result['schemas_suggested'] = True
        except ValueError:
            # Puertos ya sugeridos; esquemas opcionales
            pass
        return JsonResponse(result)
    except ValueError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    except Exception:
        logger.exception('etl_ai_action_suggest_from_instruction failed')
        return JsonResponse({'error': _('Could not suggest from the instruction.')}, status=500)


@login_required()
@staff_required
def etl_ai_text_suggest(request):
    """Sugiere attr, mode y new-attrs a partir de la instrucción y el esquema de entrada."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    from . import etl_ai
    if not etl_ai.feature_enabled():
        return JsonResponse({'error': _('AI nodes are disabled in this installation.')}, status=403)
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (TypeError, ValueError, UnicodeDecodeError):
        return JsonResponse({'error': _('Invalid JSON')}, status=400)
    try:
        instruction = (payload.get('instruction') or '').strip()
        columns = payload.get('input_schema') or payload.get('columns') or []
        suggested = etl_ai.suggest_config(
            instruction, columns, explicit_new=payload.get('new-attrs')
        )
        return JsonResponse(suggested)
    except ValueError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    except Exception:
        logger.exception('etl_ai_text_suggest failed')
        return JsonResponse({'error': _('Could not suggest the attributes.')}, status=500)


@login_required()
@staff_required
def etl_read_canvas(request):
    task_id = ''
    if request.method == 'POST':
        form = UploadFileForm(request.POST)

        if form.is_valid():

            if request.POST['jsonCanvas'] == 'false':

                id_ws = request.POST['id_ws']
                ws  = ETLworkspaces.objects.get(id=int(id_ws))
                jsonCanvas = json.loads(ws.workspace)
                if ws.parameters:
                    params = json.loads(ws.parameters)
                else:
                    params = None

                concat = ws.concat
                auth_username = ws.username

            else:
                # Ejecución desde el editor: usa el JSON del canvas actual.
                # Si el workspace ya está guardado, el estado va ligado a ese id_ws
                # para no mezclar ejecuciones entre pestañas/workspaces del mismo usuario.
                jsonCanvas = json.loads(request.POST['jsonCanvas'])
                auth_username = request.user.username
                id_ws_raw = (request.POST.get('id_ws') or '').strip()
                id_ws = None
                params = None
                concat = False
                ws = None
                if id_ws_raw:
                    try:
                        id_ws = int(id_ws_raw)
                        ws = ETLworkspaces.objects.get(id=id_ws)
                        if ws.parameters:
                            params = json.loads(ws.parameters)
                        concat = bool(ws.concat)
                    except (TypeError, ValueError, ETLworkspaces.DoesNotExist):
                        id_ws = None
                        ws = None

            enqueue = False
            if id_ws:
                if ws.can_execute(request) or ws.can_edit(request) or ws.can_edit_restrictedly(request):
                    enqueue = True
            else: # executing a workspace that has not been saved yet
                enqueue = True

            # Vista previa de un nodo («ejecutar hasta aquí»), solo desde el editor
            preview = None
            trigger = 'list' if request.POST['jsonCanvas'] == 'false' else 'editor'
            preview_node = (request.POST.get('preview_node') or '').strip()
            if preview_node and request.POST['jsonCanvas'] != 'false':
                preview = {'node_id': preview_node, 'limit': settings_geoetl.ETL_PREVIEW_ROWS}
                trigger = 'preview'
                concat = False

            if enqueue:
                # Mark Running BEFORE apply_async. With CELERY_TASK_ALWAYS_EAGER the
                # task finishes inside apply_async and sets Success/Error; writing
                # Running afterwards left the UI stuck forever.
                _mark_etl_running(
                    id_ws,
                    request.user.username,
                    ws_name=(ws.name if ws else None),
                )
                async_result = run_canvas_background.apply_async(kwargs={
                    'jsonCanvas': jsonCanvas,
                    'id_ws': id_ws,
                    'username': request.user.username,
                    'auth_username': auth_username,
                    'parameters': params,
                    'concat': concat,
                    'trigger': trigger,
                    'preview': preview,
                })
                task_id = str(async_result.id)
                _store_etl_celery_task_id(id_ws, request.user.username, task_id)


        else:
            print ('invalid form')
            print((form.errors))

    response = {
           'refresh': True,
           'task_id': task_id,
       }

    return HttpResponse(json.dumps(response, indent=4), content_type='project/json')

@login_required()
@staff_required
def etl_sheet_excel(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            f= request.POST['file']
            r = request.POST['reading']
            listSheets = etl_schema.get_sheets_excel(f, r)

            response = json.dumps(listSheets)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_schema_excel(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParamsExcel'])
            try:
                listSchema = etl_schema.get_schema_excel(jsParams['parameters'][0])
            except Exception as e:
                return HttpResponse(
                    json.dumps({'error': str(e)}),
                    content_type="application/json",
                    status=400,
                )
            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_schema_shape(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            f= request.POST['file']

            listSchema = etl_schema.get_schema_shape(f)
            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_schema_gpkg(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            f = request.POST['file']
            layer = request.POST.get('layer') or None
            payload = etl_schema.get_schema_gpkg(f, layer)
            return HttpResponse(json.dumps(payload), content_type="application/json")

@login_required
@staff_required
def test_conexion(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():

            jsParams = json.loads(request.POST['jsonParams'])

            if jsParams['type-db'] == 'PostgreSQL':

                response = etl_schema.test_postgres(jsParams['parameters'][0])

            elif jsParams['type-db'] == 'Oracle':

                response = etl_schema.test_oracle(jsParams['parameters'][0])

            elif jsParams['type-db'] == 'SQLServer':

                response = etl_schema.test_sqlserver(jsParams['parameters'][0])

            elif jsParams['type-db'] == 'SharePoint':

                response = etl_schema.test_sharepoint(jsParams['parameters'][0])

            return HttpResponse(json.dumps(response), content_type="application/json")

@login_required()
@staff_required
def etl_schema_csv(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():

            jsParams = json.loads(request.POST['jsonParamsCSV'])

            response = etl_schema.get_schema_csv(jsParams['parameters'][0])

            return HttpResponse(json.dumps(response), content_type="application/json")

@login_required()
@staff_required
def etl_schema_raster(request):
    """Bandas, CRS y tamaño de un GeoTIFF para el diálogo de la entrada ráster."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    from . import etl_raster
    try:
        params = json.loads(request.POST['jsonParamsRaster'])['parameters'][0]
        if not isinstance(params, dict):
            raise TypeError
    except (KeyError, ValueError, IndexError, TypeError):
        return JsonResponse({'error': 'Petición no válida.'}, status=400)
    try:
        return JsonResponse(etl_raster.raster_schema(params))
    except ValueError as e:
        return JsonResponse({'error': str(e)}, status=400)
    except Exception as e:
        logger.exception('Error leyendo el ráster')
        return JsonResponse({'error': 'No se puede leer el ráster: %s' % e}, status=400)


@login_required()
@staff_required
def etl_layer_publish_targets(request):
    """Almacenes y grupos de capas donde el usuario puede publicar una capa PostGIS."""
    from . import etl_raster_publish
    from .assistant.context import usable_datastores
    from .assistant.questions import publish_datastore_options

    connections = get_etl_connections_list(request)
    datastores = publish_datastore_options(usable_datastores(request, connections))
    return JsonResponse({
        'datastores': [{'value': item['value'], 'text': item['label']} for item in datastores],
        'layer_groups': etl_raster_publish.publish_targets(request.user)['layer_groups'],
        # Conexiones «API con clave» para las fuentes de sensores de la plantilla «Datos en tiempo real»
        'api_connections': [c['name'] for c in connections if c['type'] == 'api-key'],
    })


@login_required()
@staff_required
def etl_raster_publish_targets(request):
    """Workspaces y grupos de capas donde el usuario puede publicar un ráster."""
    from . import etl_raster_publish
    return JsonResponse(etl_raster_publish.publish_targets(request.user))


def _models_target_owner(request):
    """Propietario cuyos modelos se consultan: el propio usuario; un superusuario puede indicar otro."""
    requested = request.GET.get('owner') or request.POST.get('owner')
    if requested and requested != request.user.username and request.user.is_superuser:
        return requested
    return request.user.username


@login_required()
@staff_required
def etl_models_list(request):
    """Modelos predictivos guardados del usuario (con el resumen de cada versión)."""
    from . import etl_models
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET'])
    try:
        return JsonResponse({'models': etl_models.list_models(_models_target_owner(request))})
    except etl_models.ModelError as e:
        return JsonResponse({'error': str(e)}, status=400)
    except Exception:
        logger.exception('Error listando los modelos guardados')
        return JsonResponse({'error': 'No se pueden listar los modelos guardados.'}, status=500)


@login_required()
@staff_required
def etl_models_delete(request):
    """Borra un modelo guardado (o una de sus versiones). Solo los del propio usuario, o cualquiera un superusuario."""
    from . import etl_models
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    name = request.POST.get('name')
    if not name:
        return JsonResponse({'error': 'Petición no válida.'}, status=400)
    try:
        deleted = etl_models.delete_model(_models_target_owner(request), name, request.POST.get('version') or None)
        return JsonResponse({'deleted': deleted})
    except etl_models.ModelError as e:
        return JsonResponse({'error': str(e)}, status=400)
    except Exception:
        logger.exception('Error borrando un modelo guardado')
        return JsonResponse({'error': 'No se puede borrar el modelo.'}, status=500)


@login_required()
@staff_required
def etl_owners_oracle(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():

            jsParams = json.loads(request.POST['jsonParamsOracle'])

            listOwners = etl_schema.get_owners_oracle(jsParams['parameters'][0])
            response = json.dumps(listOwners)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_tables_oracle(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():

            jsParams = json.loads(request.POST['jsonParamsOracle'])

            listtabl = etl_schema.get_tables_oracle(jsParams['parameters'][0])
            response = json.dumps(listtabl)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_schema_oracle(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():

            jsParams = json.loads(request.POST['jsonParamsOracle'])

            listSchema = etl_schema.get_schema_oracle(jsParams['parameters'][0])
            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")


@login_required()
@staff_required
def etl_proced_indenova(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParamsProced'])

            listProcedures = etl_schema.get_proced_indenova(jsParams['parameters'][0])
            response = json.dumps(listProcedures)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_schema_indenova(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            #jsParams = json.loads(request.POST['jsonParamsIndenova'])
            #listSchema = etl_schema.get_schema_indenova(jsParams['parameters'][0])
            listSchema = ['idexp', 'numexp', 'issue', 'idtram', 'nametram', 'initdate', 'status', 'regnumber', 'regdate', 'adirefcatt', 'identifier', 'name', 'town', 'city', 'postalcode', 'country', 'enddate', 'url']

            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")


@login_required()
@staff_required
def etl_schema_postgresql(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParamsPostgres'])

            listSchema = etl_schema.get_schema_postgres(jsParams['parameters'][0])
            response = json.dumps(listSchema)
            return HttpResponse(response, content_type="application/json")

@login_required
@staff_required
def etl_workspace_download(request):
    lgid = request.GET['lgid']

    workspace = ETLworkspaces.objects.get(id=int(lgid))
    if workspace.can_edit(request):
        folder = "etl_workspaces"

        folder_path = os.path.join(settings.FILEMANAGER_DIRECTORY, folder)

        try:
            os.mkdir(folder_path)
        except:
            pass

        file_path = os.path.join(folder_path, workspace.name.replace(' ', '_')+'.json')

        with open(file_path, 'w') as f:
            f.write(workspace.workspace)

        if os.path.exists(file_path):
            with open(file_path, 'rb') as fh:
                response = HttpResponse(fh.read(), content_type="application/txt")
                response['Content-Disposition'] = 'inline; filename=' + os.path.basename(file_path)
                return response

@login_required
@staff_required
def etl_workspace_upload(request):
    name = request.POST['name']
    desc = request.POST['description']
    file = request.POST['file']
    user = request.POST['username']
    id = None

    exists = name_user_exists(id, name, user)

    if exists:
        response = {
            'exists': 'true',
        }
        return HttpResponse(json.dumps(response, indent=4), content_type='folder/json')

    f = open(file[7:], 'r')

    workspace = ETLworkspaces(
        name = name,
        description = desc,
        workspace = f.read(),
        username = user
    )
    workspace.save()
    etl_versions.safe_record(workspace, request.user.username, origin='upload')

    f.close()

    response = {}
    return render(request, 'dashboard_geoetl_workspaces_list.html', _ctx(response))

@login_required()
@staff_required
def etl_schema_kml(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            f = request.POST['file']

            listSchema = etl_schema.get_schema_kml(f)
            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_schemas_name_postgres(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParams'])
            listSchema = etl_schema.get_schema_name_postgres(jsParams['parameters'][0])
            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_table_name_postgres(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParams'])
            listSchema = etl_schema.get_table_name_postgres(jsParams['parameters'][0])
            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")


@login_required()
@staff_required
def etl_workspace_is_running(request):
    if request.method == 'POST':
        statusModel  = ETLstatus.objects.all()

        response = {"run": 'false'}

        for sm in statusModel:
            if sm.status in ('Running', etl_cancel.STOPPING):
                response['run'] = 'true'
                break

        if response['run'] == 'false' and request.user.is_superuser:
            _drop_etl_temp_schemas()

    return HttpResponse(json.dumps(response, indent=4), content_type='folder/json')

@login_required()
@superuser_required
def etl_clean_tmp_tables(request):
    # Borra las tablas temporales de todos los usuarios: solo superusuario y por POST (CSRF).
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    _drop_etl_temp_schemas()
    return JsonResponse({'ok': True})


def _drop_etl_temp_schemas():
    connection_params = GEOETL_DB

    user = connection_params.get('user')
    schema = connection_params.get('schema')
    vis_schema = 'etl_visualizer'

    connection = psycopg2.connect(user = connection_params["user"], password = connection_params["password"], host = connection_params["host"], port = connection_params["port"], database = connection_params["database"])
    cursor = connection.cursor()

    # Clean ETL temporary schema
    drop_schema = sql.SQL("DROP SCHEMA {schema} CASCADE;").format(
        schema = sql.SQL(schema)
    )
    cursor.execute(drop_schema)
    connection.commit()

    create_schema = sql.SQL("CREATE SCHEMA IF NOT EXISTS {schema} AUTHORIZATION {user};").format(
        schema = sql.SQL(schema),
        user = sql.SQL(user)
    )
    cursor.execute(create_schema)
    connection.commit()

    # Clean ETL Visualizer schema (drop all session tables)
    cursor.execute(
        sql.SQL("DROP SCHEMA IF EXISTS {schema} CASCADE;").format(schema=sql.Identifier(vis_schema))
    )
    connection.commit()

    cursor.execute(
        sql.SQL("CREATE SCHEMA IF NOT EXISTS {schema} AUTHORIZATION {user};").format(
            schema=sql.Identifier(vis_schema),
            user=sql.SQL(user)
        )
    )
    connection.commit()

    connection.close()
    cursor.close()

    # Remove all visualizer session records (cascades to ETLVisualizerLayer)
    ETLVisualizerSession.objects.all().delete()

    # Clear visualizer_session_id from all ETLstatus entries so the
    # "Open Visualizer" button no longer appears in the workspace list
    ETLstatus.objects.all().update(visualizer_session_id=None)


@login_required()
@staff_required
def get_workspace_parameters(request):
    if request.method == 'POST':

        ws = ETLworkspaces.objects.get(id = request.POST['id'])
        if ws.can_edit(request):
            if ws.parameters:

                response = json.loads(ws.parameters)
                try:
                    response['json-user-params'] = json.dumps(response['json-user-params'])
                except:
                    response['json-user-params'] = json.dumps({})
            else:
                response = {"db": "",
                            "sql-before": "",
                            "sql-after": "",
                            "json-user-params": json.dumps({}),
                            "checkbox-user-params": "",
                            "get_loop-user-params": [],
                            "loop-user-params": "",
                            "radio-params-user": "",
                            "init-loop-integer-user-params": 0,
                            "end-loop-integer-user-params": 0,
                            "get_schema-name-user-params": [],
                            "schema-name-user-params": "",
                            "get_table-name-user-params": [],
                            "table-name-user-params": "",
                            "get_attr-name-user-params": [],
                            "attr-name-user-params": ""
                            }

            try:
                send_mail_params = SendEmails.objects.get(etl_ws_id = request.POST['id'])
                response['checkbox-send-mail-after'] = str(send_mail_params.send_after).capitalize()
                response['checkbox-send-mail-fails'] = str(send_mail_params.send_fails).capitalize()
                response['emails'] = send_mail_params.emails

            except:

                response['checkbox-send-mail-after'] = 'False'
                response['checkbox-send-mail-fails'] = 'False'
                response['email'] = ''
                
            try:
                
                send_endpoint_params = SendEndpoint.objects.get(etl_ws_id = request.POST['id'])
                response['checkbox-send-endpoint-after'] = send_endpoint_params.send_after
                response['checkbox-send-endpoint-fails'] = send_endpoint_params.send_fails
                response['url-endpoint'] = send_endpoint_params.url
                response['parameters-endpoint'] = send_endpoint_params.parameters
                response['method-endpoint'] = SendEndpoint.clean_method(send_endpoint_params.method)

                
            except:

                response['checkbox-send-endpoint-after'] = 'False'
                response['checkbox-send-endpoint-fails'] = 'False'
                response['url-endpoint'] = ''
                response['parameters-endpoint'] = ''
                response['method-endpoint'] = 'POST'

            # Obtener conexiones filtradas por permisos ETL
            response['dbcs'] = get_etl_connections_list(request)


            return HttpResponse(json.dumps(response, indent=4), content_type='folder/json')
        return HttpResponse(json.dumps({"status": "error"}, indent=4), content_type='folder/json')

@login_required()
@staff_required
def set_workspace_parameters(request):
    if request.method == 'POST':

        ws = ETLworkspaces.objects.get(id = request.POST['id'])
        if ws.can_edit(request):

            sql_before = request.POST['sql-before'].splitlines()
            sql_after = request.POST['sql-after'].splitlines()



            params = '{"db": "'+request.POST['db']
            params +='", "sql-before": '+str(sql_before).replace("'", '"')
            params += ', "sql-after": '+str(sql_after).replace("'", '"')
            params += ', "json-user-params": '+request.POST['json-user-params']
            params += ', "checkbox-user-params": "'+request.POST['checkbox-user-params']
            params += '", "get_loop-user-params": ["'+request.POST['get_loop-user-params']
            params += '"], "loop-user-params": "'+request.POST['loop-user-params']
            params += '", "radio-params-user": "'+request.POST['radio-params-user']
            params += '", "init-loop-integer-user-params": '+request.POST['init-loop-integer-user-params']
            params += ', "end-loop-integer-user-params": '+request.POST['end-loop-integer-user-params']
            params += ', "get_schema-name-user-params": ["'+request.POST['get_schema-name-user-params']
            params += '"], "schema-name-user-params": "'+request.POST['schema-name-user-params']
            params += '", "get_table-name-user-params": ["'+request.POST['get_table-name-user-params']
            params += '"], "table-name-user-params": "'+request.POST['table-name-user-params']
            params += '", "get_attr-name-user-params": ["'+request.POST['get_attr-name-user-params']
            params += '"], "attr-name-user-params": "'+request.POST['attr-name-user-params']
            params += '"}'

            ws.parameters = params
            ws.save()

            try:
                send_mail_params = SendEmails.objects.get(etl_ws_id = request.POST['id'])

                send_mail_params.send_after = request.POST['checkbox-send-mail-after']
                send_mail_params.send_fails = request.POST['checkbox-send-mail-fails']
                send_mail_params.emails = request.POST['emails']
                send_mail_params.save()

            except:

                send_mail_params = SendEmails(
                    send_after = request.POST['checkbox-send-mail-after'],
                    send_fails = request.POST['checkbox-send-mail-fails'],
                    emails = request.POST['emails'],
                    etl_ws_id = request.POST['id']
                )
                send_mail_params.save()
                
            try:
                send_endpoint_params = SendEndpoint.objects.get(etl_ws_id = request.POST['id'])
                
                send_endpoint_params.send_after = request.POST['checkbox-send-endpoint-after']
                send_endpoint_params.send_fails = request.POST['checkbox-send-endpoint-fails']
                send_endpoint_params.url = request.POST['url-endpoint']
                send_endpoint_params.parameters = request.POST['parameters-endpoint']
                send_endpoint_params.method = SendEndpoint.clean_method(request.POST['method-endpoint'])
                send_endpoint_params.save()

            except:
                
                send_endpoint_params = SendEndpoint(
                    send_after = request.POST['checkbox-send-endpoint-after'],
                    send_fails = request.POST['checkbox-send-endpoint-fails'],
                    url = request.POST['url-endpoint'],
                    parameters = request.POST['parameters-endpoint'],
                    method = SendEndpoint.clean_method(request.POST['method-endpoint']),
                    etl_ws_id = request.POST['id']
                )
                send_endpoint_params.save()

            response = {}

            return HttpResponse(json.dumps(response, indent=4), content_type='folder/json')
        else:
            return HttpResponse(json.dumps({"result": "error"}, indent=4), content_type='folder/json')


@login_required()
@staff_required
def etl_entities_segex(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParamsEntities'])

            listEntities = etl_schema.get_entities_segex(jsParams['parameters'][0])

            response = json.dumps(listEntities)

            return HttpResponse(response, content_type="application/json")

@public_api_throttle()
def etl_types_segex(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParamsTypes'])

            listTypes = etl_schema.get_types_segex(jsParams['parameters'][0])

            response = json.dumps(listTypes)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_enterapi_last_download(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParamsEnterApi'])
            params = jsParams['parameters'][0]
            api_conn = etl_schema.get_enterapi_connection_params(params['api'])
            epigrafe = params.get('epigrafe') or 'inmuebles'
            id_ws = params.get('id_ws')
            last_download = None
            if id_ws not in (None, ''):
                try:
                    row = enterapi_LastDownload.objects.get(
                        id_ws=int(id_ws),
                        entity=api_conn['entity'],
                        epigraph=epigrafe,
                    )
                    last_download = row.last_download.date().isoformat()
                except (enterapi_LastDownload.DoesNotExist, ValueError, TypeError):
                    last_download = None
            return HttpResponse(
                json.dumps({'last_download': last_download}),
                content_type='application/json',
            )

@login_required()
@staff_required
def etl_cadastral_data(request):
    """Ventana del nodo «Datos catastrales»: catálogo de datos y, con «ref», prueba con una referencia."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    from . import catastro_data

    catalog = []
    for item in catastro_data.catalog_for_client():
        item['label'] = _(item['label'])
        item['group_label'] = _(item['group'])
        catalog.append(item)
    response = {'catalog': catalog, 'probe': None}

    ref = (request.POST.get('ref') or '').strip()
    if ref:
        refs = catastro_data.extract_refs(ref)
        if len(refs) != 1:
            response['probe'] = {'error': _('Enter one cadastral reference of 14 or 20 characters.')}
            return JsonResponse(response)
        ref = refs[0]
        if etl_tasks.reserve_cadastral_request() > 0:
            response['probe'] = {'error': _('The hourly limit of requests to the Cadastre has been reached. Try again later.')}
            return JsonResponse(response)
        try:
            root = catastro_data.fetch(ref)
        except Exception as e:
            logger.warning('etl_cadastral_data: %s: %s', ref, e)
            response['probe'] = {'error': _('The Cadastre did not respond. Try again later.')}
            return JsonResponse(response)
        fields = [{'key': f['key'], 'path': None, 'column': f['key'], 'type': f['type']}
                  for f in catastro_data.CATALOG]
        values = catastro_data.extract(root, fields)
        units = catastro_data.units_of(root)
        classes = sorted(set(filter(None, (catastro_data.CATALOG_BY_KEY['clase']['get'](u) for u in units))))
        response['probe'] = {
            'ref': ref,
            'error': catastro_data.error_of(root),
            'classes': classes,
            'values': values,
            'paths': [{'path': p, 'value': v} for p, v in catastro_data.leaf_paths(root)],
        }
    return JsonResponse(response)

@login_required()
@staff_required
def etl_schema_json(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():

            jsParams = json.loads(request.POST['jsonParamsJSON'])

            listSchema = etl_schema.get_schema_json(jsParams['parameters'][0])

            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_arcgis_service(request):
    """Diálogo del nodo ArcGIS: capas de un servicio, campos de una capa y columnas que dejará el nodo.

    Si el servicio falla responde {"error": "..."} con estado 400 para enseñarlo en el diálogo.
    """
    from . import etl_arcgis
    if request.method != 'POST':
        return HttpResponse(status=405)
    actions = {'layers': lambda p: etl_arcgis.list_layers(p.get('url')),
               'layer': etl_arcgis.layer_info,
               'schema': etl_arcgis.schema}
    try:
        payload = json.loads(request.POST.get('jsonParamsArcgis') or '{}')
        action = actions[payload.get('action')]
        params = dict((payload.get('parameters') or [{}])[0] or {})
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return JsonResponse({'error': _('Invalid parameters')}, status=400)
    try:
        return JsonResponse(action(params))
    except etl_arcgis.ArcgisError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    except Exception:
        logger.exception('Nodo ArcGIS: %s', payload.get('action'))
        return JsonResponse({'error': _('The source could not be read')}, status=400)


SENSOR_NODE_TYPES = ('input_Fiware', 'input_SensorThings', 'input_Sentilo')


@login_required()
@staff_required
def etl_schema_sensors(request):
    """Columnas de un nodo de sensores (FIWARE, SensorThings, Sentilo) leyendo la fuente de verdad.

    Responde {"schema": [...]} o, si la fuente falla, {"error": "..."} con estado 400 para enseñarlo en el diálogo.
    """
    from . import etl_sensor_nodes, etl_sensors
    if request.method != 'POST':
        return HttpResponse(status=405)
    try:
        payload = json.loads(request.POST.get('jsonParamsSensors') or '{}')
        node_type = payload.get('type')
        params = (payload.get('parameters') or [{}])[0] or {}
    except (ValueError, TypeError, IndexError, AttributeError):
        return JsonResponse({'error': _('Invalid parameters')}, status=400)
    if node_type not in SENSOR_NODE_TYPES:
        return JsonResponse({'error': _('Invalid parameters')}, status=400)
    connection_name = str(params.get('api') or '').strip()
    if connection_name and not get_etl_connections(request).filter(name=connection_name).exists():
        return JsonResponse({'error': _('You cannot use this connection')}, status=403)
    try:
        columns = etl_sensor_nodes.schema_columns(node_type, params)
    except etl_sensors.SensorSourceError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    except Exception:
        logger.exception('Esquema del nodo %s', node_type)
        return JsonResponse({'error': _('The source could not be read')}, status=400)
    return JsonResponse({'schema': columns})


@login_required()
@staff_required
def etl_schema_padron_alba(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():

            jsParams = json.loads(request.POST['jsonParamsJSON'])

            listSchema = etl_schema.get_schema_padron_alba(jsParams['parameters'][0])

            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_xml_tags(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            f = request.POST['file']
            r = request.POST['reading']
            listTagsLevels = etl_schema.get_xml_tags(f, r)

            response = json.dumps(listTagsLevels)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def get_workspaces(request):

    response = {
        'workspaces': sorted(get_list(request, False, True), key=lambda d: d['id'])
    }

    return HttpResponse(json.dumps(response), content_type="application/json")

@login_required()
@staff_required
def etl_concatenate_workspace_update(request):
    if request.method == 'POST':
        name = request.POST.get('name')
        description = request.POST.get('description')
        workspace = request.POST.get('workspace')
        periodic_task = request.POST.get('checked')
        set_superuser = request.POST.get('superuser')
        try:
            id = int(request.POST.get('id'))
            ws = ETLworkspaces.objects.get(id = id)
            if not ws.can_edit(request):
                return HttpResponse(json.dumps({'status': 'not allowed'}, indent=4), content_type='folder/json')
            params = ws.parameters
        except:
            ws = ETLworkspaces()
            params = None
        try:
            _etl_workspace_update(ws, request, name, description, workspace, params, True, periodic_task, set_superuser)
            # Ejecutar cleanup de tareas huérfanas después de la actualización
            cleanup_orphan_canvas_tasks()
        except EtlWorkspaceExists:
            response = {
                'exists': 'true',
            }
            return HttpResponse(json.dumps(response, indent=4), content_type='folder/json')
        except ValueError as e:
            return HttpResponse(
                json.dumps({'error': str(e)}),
                status=400,
                content_type='application/json',
            )

    return redirect(reverse('etl_workspace_list') + '?tab=concat')

@login_required()
@staff_required
def etl_tables_sqlserver(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():

            jsParams = json.loads(request.POST['jsonParamsSQLServer'])

            listtabl = etl_schema.get_tables_sqlserver(jsParams['parameters'][0])
            response = json.dumps(listtabl)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def etl_schemas_sqlserver(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():

            jsParams = json.loads(request.POST['jsonParamsSQLServer'])

            listSchema = etl_schema.get_schemas_sqlserver(jsParams['parameters'][0])
            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")


@login_required()
@staff_required
def etl_data_schema_sqlserver(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():

            jsParams = json.loads(request.POST['jsonSqlServer'])

            listSchema = etl_schema.get_data_schemas_sqlserver(jsParams['parameters'][0])
            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def get_emails(request):

    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
    
            users = User.objects.all()
            emails = []

            for user in users:
                if user.email not in emails:
                    emails.append(user.email)

            response = json.dumps(emails)

            return HttpResponse(response, content_type="application/json")

@login_required()
@staff_required
def get_status_msg(request):
    
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            # Usar filter().first() para evitar MultipleObjectsReturned
            statusModel = ETLstatus.objects.filter(id_ws=request.POST['id_ws']).first()
            
            if statusModel:
                response = {
                    'status': statusModel.status,
                    'message': statusModel.message
                }
            else:
                response = {
                    'status': '',
                    'message': 'No status found'
                }
            
            return HttpResponse(json.dumps(response), content_type="application/json")
        
@login_required()
@staff_required
def etl_schema_padron_atm(request):
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():

            jsParams = json.loads(request.POST['jsonParams'])

            listSchema = etl_schema.get_schema_padron_atm(jsParams['parameters'][0])
            response = json.dumps(listSchema)

            return HttpResponse(response, content_type="application/json")        
        

@login_required()
@staff_required
def etl_sharepoint_drives(request):
    """Obtiene las bibliotecas de documentos (drives) de un sitio SharePoint."""
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParams'])
            drives = etl_schema.get_sharepoint_drives(jsParams['parameters'][0])
            return HttpResponse(json.dumps(drives), content_type="application/json")

@login_required()
@staff_required
def etl_sharepoint_browse(request):
    """Lista el contenido de una carpeta en SharePoint."""
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParams'])
            contents = etl_schema.get_sharepoint_folder_contents(jsParams['parameters'][0])
            return HttpResponse(json.dumps(contents), content_type="application/json")

@login_required()
@staff_required
def etl_sharepoint_sheets(request):
    """Obtiene las hojas de un archivo Excel de SharePoint."""
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParams'])
            sheets = etl_schema.get_sharepoint_excel_sheets(jsParams['parameters'][0])
            return HttpResponse(json.dumps(sheets), content_type="application/json")

@login_required()
@staff_required
def etl_schema_sharepoint(request):
    """Obtiene el esquema (columnas) de un archivo de SharePoint según el formato."""
    if request.method == 'POST':
        form = UploadFileForm(request.POST)
        if form.is_valid():
            jsParams = json.loads(request.POST['jsonParams'])
            schema = etl_schema.get_schema_sharepoint(jsParams['parameters'][0])
            return HttpResponse(json.dumps(schema), content_type="application/json")


def update_clean_temp_tables_task(ttl_hours):
    my_task_name = 'gvsigol_plugin_geoetl.clean_old_temp_tables'
    half_ttl = max(1, int(ttl_hours / 2))  # Evitamos 0

    interval, _ = IntervalSchedule.objects.get_or_create(
        every=half_ttl,
        period=IntervalSchedule.HOURS
    )

    task, created = PeriodicTask.objects.get_or_create(name=my_task_name)
    task.interval = interval
    task.task = 'gvsigol_plugin_geoetl.tasks.clean_old_temp_tables'
    if task.last_run_at is None:
        task.last_run_at = _initial_last_run_at()
    task.save()
    

@login_required()
@staff_required
def update_ttl(request):
    if request.method == "POST":
        try:
            ttl_hours = int(request.POST.get("ttl_hours", 24))
            settings, _ = ETLPluginSettings.objects.get_or_create(id=1)
            settings.ttl_hours = ttl_hours
            settings.save()
            
            update_clean_temp_tables_task(ttl_hours)
            
            return JsonResponse({"status": "ok", "ttl_hours": ttl_hours})
        except Exception as e:
            return JsonResponse({"status": "error", "message": str(e)}, status=400)
    return JsonResponse({"status": "error", "message": "Método no permitido"}, status=405)

# ─────────────────────────────────────────────────────────────────────────────
# Visualizer API views
# ─────────────────────────────────────────────────────────────────────────────

import re as _re


def _parse_extent(extent_str):
    """
    Convert PostGIS ST_Extent string like 'BOX(xmin ymin,xmax ymax)'
    to [xmin, ymin, xmax, ymax] list of floats, or None on failure.
    """
    if not extent_str:
        return None
    m = _re.search(r'BOX\(([^ ]+) ([^,]+),([^ ]+) ([^)]+)\)', extent_str)
    if m:
        return [float(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4))]
    return None


def _union_extents(extents):
    """Return the bounding box that contains all extents."""
    valid = [e for e in extents if e]
    if not valid:
        return None
    xmin = min(e[0] for e in valid)
    ymin = min(e[1] for e in valid)
    xmax = max(e[2] for e in valid)
    ymax = max(e[3] for e in valid)
    return [xmin, ymin, xmax, ymax]


@login_required()
def etl_visualizer_config(request, session_id):
    """
    GET /etl/visualizer/<session_id>/config/
    Returns session metadata + list of layers + supported CRS from settings.
    """
    try:
        session = ETLVisualizerSession.objects.get(session_id=session_id)
    except ETLVisualizerSession.DoesNotExist:
        return JsonResponse({'error': 'Session not found'}, status=404)

    # Map PostgreSQL udt_name → simple type used by Filter component
    _PG_TYPE_MAP = {
        'int2': 'integer', 'int4': 'integer', 'int8': 'integer',
        'float4': 'double', 'float8': 'double', 'numeric': 'double',
        'bool': 'boolean',
        'date': 'date', 'timestamp': 'date', 'timestamptz': 'date',
    }

    layers_data = []
    extents = []

    try:
        con_fields = psycopg2.connect(
            user=GEOETL_DB["user"], password=GEOETL_DB["password"],
            host=GEOETL_DB["host"], port=GEOETL_DB["port"],
            database=GEOETL_DB["database"]
        )
        cur_fields = con_fields.cursor()
    except Exception:
        con_fields = None
        cur_fields = None

    for layer in session.layers.all():
        parsed = _parse_extent(layer.extent_3857)
        extents.append(parsed)

        # _rowid is a synthetic PK added at query time via row_number()
        fields = [
            {
                'name': '_rowid',
                'translate': '#',
                'visible': False,
                'type': 'integer',
                'pk': 'YES',
            }
        ]
        if cur_fields:
            try:
                cur_fields.execute(
                    """
                    SELECT column_name, udt_name
                    FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = %s
                      AND column_name NOT IN ('geom', 'gvsig_etl_rowid')
                      AND udt_name NOT IN ('geometry', 'geography')
                    ORDER BY ordinal_position
                    """,
                    ('etl_visualizer', layer.table_name)
                )
                for col_name, udt in cur_fields.fetchall():
                    fields.append({
                        'name': col_name,
                        'translate': col_name,
                        'visible': True,
                        'type': _PG_TYPE_MAP.get(udt, 'text'),
                        'pk': 'NO',
                    })
            except Exception:
                fields = [fields[0]]  # keep only _rowid on error

        layers_data.append({
            'id': layer.id,
            'name': layer.name,
            'layer_group': layer.layer_group,
            'color': layer.color,
            'has_geometry': layer.has_geometry,
            'feature_count': layer.feature_count,
            'truncated': layer.truncated,
            'extent': parsed,
            'layer_order': layer.layer_order,
            'fields': fields,
        })

    if cur_fields:
        cur_fields.close()
    if con_fields:
        con_fields.close()

    combined_extent = _union_extents(extents)

    # Build supported CRS list from Django settings (same format as the viewer)
    supported_crs = core_utils.get_supported_crs_array()

    from django.conf import settings as _dj_settings
    # Absolute URL so the SPA (:9000) can load static from the Django host.
    logo_url = request.build_absolute_uri(_dj_settings.STATIC_URL + 'img/no_project.png')

    return JsonResponse({
        'session_id': str(session.session_id),
        'layers': layers_data,
        'combined_extent': combined_extent,
        'supported_crs': supported_crs,
        'logo_url': logo_url,
        'title': None,  # frontend i18n (Visualizador ETL)
    })


@login_required()
def etl_visualizer_layer_features(request, layer_id):
    """
    GET /etl/visualizer/layer/<layer_id>/features/
        ?bbox=xmin,ymin,xmax,ymax   (optional, EPSG:3857)
        &limit=5000                  (optional, default 5000, max 10000)

    Returns a GeoJSON FeatureCollection for layers with geometry,
    or a JSON object with a 'rows' array for tabular layers.
    """
    try:
        layer = ETLVisualizerLayer.objects.select_related('session').get(id=layer_id)
    except ETLVisualizerLayer.DoesNotExist:
        return JsonResponse({'error': 'Layer not found'}, status=404)

    bbox_param = request.GET.get('bbox', '')
    try:
        offset = int(request.GET.get('offset', 0))
    except (ValueError, TypeError):
        offset = 0
    try:
        batch_size = min(int(request.GET.get('batch_size', 100000)), 500000)
    except (ValueError, TypeError):
        batch_size = 100000

    table_name = layer.table_name
    vis_schema = 'etl_visualizer'

    try:
        con = psycopg2.connect(
            user=GEOETL_DB["user"], password=GEOETL_DB["password"],
            host=GEOETL_DB["host"], port=GEOETL_DB["port"],
            database=GEOETL_DB["database"]
        )
        cur = con.cursor()

        if layer.has_geometry:
            # Get non-geom column names
            cur.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = %s AND table_name = %s
                  AND column_name != 'geom'
                  AND udt_name NOT IN ('geometry', 'geography')
                ORDER BY ordinal_position
                """,
                (vis_schema, table_name)
            )
            prop_cols = [row[0] for row in cur.fetchall()]

            prop_sql = sql.SQL(', ').join([sql.Identifier(c) for c in prop_cols])

            if bbox_param and ',' in bbox_param:
                try:
                    parts = [float(v) for v in bbox_param.split(',')]
                    xmin, ymin, xmax, ymax = parts[0], parts[1], parts[2], parts[3]
                    where_clause = sql.SQL(
                        "WHERE ST_Intersects(geom, ST_MakeEnvelope({xmin},{ymin},{xmax},{ymax},3857))"
                    ).format(
                        xmin=sql.Literal(xmin), ymin=sql.Literal(ymin),
                        xmax=sql.Literal(xmax), ymax=sql.Literal(ymax),
                    )
                except (ValueError, IndexError):
                    where_clause = sql.SQL("")
            else:
                where_clause = sql.SQL("")

            # Count total for pagination metadata
            count_q = sql.SQL(
                "SELECT COUNT(*) FROM {schema}.{tbl} {where}"
            ).format(
                schema=sql.Identifier(vis_schema),
                tbl=sql.Identifier(table_name),
                where=where_clause,
            )
            cur.execute(count_q)
            total = cur.fetchone()[0]

            query = sql.SQL(
                "SELECT gvsig_etl_rowid AS _rowid, {props}, ST_AsGeoJSON(geom) AS _geom_json "
                "FROM {schema}.{tbl} {where} "
                "ORDER BY gvsig_etl_rowid "
                "LIMIT {lim} OFFSET {off}"
            ).format(
                props=prop_sql,
                schema=sql.Identifier(vis_schema),
                tbl=sql.Identifier(table_name),
                where=where_clause,
                lim=sql.Literal(batch_size),
                off=sql.Literal(offset),
            )
            cur.execute(query)
            rows = cur.fetchall()
            col_names = [desc[0] for desc in cur.description]

            features = []
            for row in rows:
                props = {}
                geom_json = None
                for i, col in enumerate(col_names):
                    if col == '_geom_json':
                        geom_json = row[i]
                    else:
                        val = row[i]
                        if hasattr(val, 'isoformat'):
                            val = val.isoformat()
                        props[col] = val
                if geom_json:
                    features.append({
                        'type': 'Feature',
                        'geometry': json.loads(geom_json),
                        'properties': props,
                    })

            result = {
                'type': 'FeatureCollection',
                'features': features,
                'total': total,
                'offset': offset,
                'batch_size': batch_size,
            }
            cur.close()
            con.close()
            return JsonResponse(result)

        else:
            # Tabular data — no geometry
            count_q = sql.SQL("SELECT COUNT(*) FROM {schema}.{tbl}").format(
                schema=sql.Identifier(vis_schema),
                tbl=sql.Identifier(table_name),
            )
            cur.execute(count_q)
            total = cur.fetchone()[0]

            query = sql.SQL(
                "SELECT * FROM {schema}.{tbl} "
                "ORDER BY gvsig_etl_rowid "
                "LIMIT {lim} OFFSET {off}"
            ).format(
                schema=sql.Identifier(vis_schema),
                tbl=sql.Identifier(table_name),
                lim=sql.Literal(batch_size),
                off=sql.Literal(offset),
            )
            cur.execute(query)
            rows = cur.fetchall()
            col_names = [desc[0] for desc in cur.description]

            result_rows = []
            for row in rows:
                r = {}
                for i, col in enumerate(col_names):
                    val = row[i]
                    if hasattr(val, 'isoformat'):
                        val = val.isoformat()
                    r[col] = val
                result_rows.append(r)

            cur.close()
            con.close()
            return JsonResponse({'rows': result_rows, 'columns': col_names, 'total': total, 'offset': offset})

    except Exception as e:
        logger.exception("etl_visualizer_layer_features error: %s", e)
        return JsonResponse({'error': str(e)}, status=500)


# ---------------------------------------------------------------------------
# featureapi-compatible proxy views for ETL Visualizer layers
# ---------------------------------------------------------------------------
#
# Architecture note:
#   The actual SQL logic lives in plugin_featureapi.api_geojson_layer as pure
#   Python functions that accept (request, layer, con).  This plugin owns the
#   HTTP endpoints, resolves ETLVisualizerLayer, opens the DB connection, and
#   delegates to those functions.  This way plugin_featureapi has zero
#   dependency on plugin_geoetl.
#
# URL prefix (registered in plugin_geoetl/urls.py):
#   /etl/geojson/<layer_id>/layers/<dummy>/...
#
# Frontend featureapi_endpoint in etl-visualizer/Utils.js:
#   /etl/geojson/${etlLayerId}
# ---------------------------------------------------------------------------

from gvsigol_plugin_featureapi import api_geojson_layer as featureapi_geojson

ETL_VISUALIZER_SCHEMA = 'etl_visualizer'


def _etl_layer_resolve_and_connect(layer_id):
    """
    Resolve an ETLVisualizerLayer by id and open a psycopg2 connection.

    Returns (layer, con) where layer exposes .table_name, .schema and
    .has_geometry — the duck-type interface expected by featureapi_geojson
    functions — or (None, None) if the layer does not exist.
    """
    try:
        layer = ETLVisualizerLayer.objects.get(id=layer_id)
    except ETLVisualizerLayer.DoesNotExist:
        return None, None

    # Attach the schema attribute that featureapi functions expect.
    # ETLVisualizerLayer stores its data in the dedicated visualizer schema.
    layer.schema = ETL_VISUALIZER_SCHEMA

    con = psycopg2.connect(
        user=GEOETL_DB["user"], password=GEOETL_DB["password"],
        host=GEOETL_DB["host"], port=GEOETL_DB["port"],
        database=GEOETL_DB["database"],
    )
    return layer, con


def etl_geojson_features(request, layer_id, dummy=None):
    """Proxy → featureapi_geojson.geojson_layer_features."""
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Authentication required'}, status=401)
    layer, con = _etl_layer_resolve_and_connect(layer_id)
    if layer is None:
        return JsonResponse({'error': 'Layer not found'}, status=404)
    return featureapi_geojson.geojson_layer_features(request, layer, con)


def etl_geojson_fieldoptions(request, layer_id, dummy=None):
    """Proxy → featureapi_geojson.geojson_layer_fieldoptions."""
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Authentication required'}, status=401)
    layer, con = _etl_layer_resolve_and_connect(layer_id)
    if layer is None:
        return JsonResponse({'error': 'Layer not found'}, status=404)
    return featureapi_geojson.geojson_layer_fieldoptions(request, layer, con)


def etl_geojson_fieldoptions_paginated(request, layer_id, dummy=None):
    """Proxy → featureapi_geojson.geojson_layer_fieldoptions_paginated."""
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Authentication required'}, status=401)
    layer, con = _etl_layer_resolve_and_connect(layer_id)
    if layer is None:
        return JsonResponse({'error': 'Layer not found'}, status=404)
    return featureapi_geojson.geojson_layer_fieldoptions_paginated(request, layer, con)


def etl_geojson_single_feature(request, layer_id, rowid, dummy=None):
    """Proxy → featureapi_geojson.geojson_layer_single_feature."""
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Authentication required'}, status=401)
    layer, con = _etl_layer_resolve_and_connect(layer_id)
    if layer is None:
        return JsonResponse({'error': 'Layer not found'}, status=404)
    return featureapi_geojson.geojson_layer_single_feature(request, layer, con, rowid)


_PG_TYPE_MAP_GLOBAL = {
    'int2': 'integer', 'int4': 'integer', 'int8': 'integer',
    'float4': 'double', 'float8': 'double', 'numeric': 'double',
    'bool': 'boolean',
    'date': 'date', 'timestamp': 'date', 'timestamptz': 'date',
}
