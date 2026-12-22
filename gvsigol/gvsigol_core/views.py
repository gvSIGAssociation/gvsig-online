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
@author: Javier Rodrigo <jrodrigo@scolab.es>
'''
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from django.db.models import Q
from gvsigol_core.utils import get_supported_crs, get_user_projects, get_user_applications, get_available_tools
from gvsigol_symbology.models import StyleLayer, Rule as SymbologyRule
from gvsigol_symbology.scale_range import style_scale_range
from gdaltools.metadata import project
from gvsigol_core.models import SharedView
from django.http.response import JsonResponse
from gvsigol_core import forms
from gvsigol_core import docs_center
from gvsigol.basetypes import CloneConf
from gvsigol_auth import auth_backend
from django.shortcuts import render, HttpResponse, redirect, get_object_or_404
from django.http import FileResponse, HttpResponseForbidden
from .models import Project, ProjectLayerGroup, ProjectRole, Application, ApplicationRole, UserHomeOrder
from gvsigol_services.models import Server, Workspace, Datastore, Layer, LayerGroup, ServiceUrl, LayerReadRole, LayerGroupRole, SqlView
from django.contrib.auth.decorators import login_required
from django.utils.translation import gettext as _, ngettext
from django.contrib.auth.models import User, AnonymousUser
from django.urls import reverse
from gvsigol_auth.utils import superuser_required, is_superuser, staff_required, get_primary_user_role_details
from . import utils as core_utils
from gvsigol_services import geographic_servers, utils, backend_postgis
from gvsigol_services.utils import paginate
from django.views.decorators.cache import cache_control
from gvsigol import settings
from django.conf import settings as django_settings
import gvsigol_services.utils as services_utils
from gvsigol_services import basemap_catalog
from gvsigol_services import detailed_info as detailed_info_utils
from operator import itemgetter
from django.core.mail import send_mail
from owslib.wmts import WebMapTileService
from django.utils import timezone
import gvsigol
from urllib.parse import urlparse, quote, unquote, urljoin, urlencode
import random
import datetime
import string
import json
import ast
import re
import os
import uuid
import unicodedata

from django.views.decorators.clickjacking import xframe_options_exempt
from actstream import action
from gvsigol_statistics.events import record_event, actor_for, VERB_PROJECT, CHANNEL_CLASSIC
from actstream.models import Action
from iso639 import languages
from django.core.exceptions import PermissionDenied
from django.db.utils import OperationalError, ProgrammingError
from django.utils.crypto import get_random_string
from gvsigol_core.forms import CloneProjectForm
from django.contrib import messages
from django.shortcuts import redirect
from gvsigol_auth import signals
from gvsigol_core.middleware import GVSIGOL_SET_STATIC_CACHE_RESPONSE_KEY


_valid_projectname_regex=re.compile("^[a-zA-Z0-9_\-]+$")
import logging
from gvsigol_core.public_api.throttling import public_api_throttle
logger = logging.getLogger("gvsigol")

def role_deleted_handler(sender, **kwargs):
    try:
        role = kwargs['role']
        ProjectRole.objects.filter(role=role).delete()
        ApplicationRole.objects.filter(role=role).delete()
    except Exception as e:
        print(e)
        pass

def connect_signals():
    signals.role_deleted.connect(role_deleted_handler)

connect_signals()

def _sort_key_no_accents(s):
    """Clave alfabética estable: ignora espacios, marcas y prefijos de puntuación.

    Un título como « Seccions…» o «*Seccions…» debe ordenarse con la S, no delante
    de la A. La comparación es por puntos de código sobre el texto ya normalizado,
    así el orden no depende de la collation de la base de datos.
    """
    if not s:
        return ''
    nfd = unicodedata.normalize('NFD', s.strip().casefold())
    cleaned = ''.join(
        c for c in nfd
        if unicodedata.category(c) not in ('Mn', 'Cc', 'Cf')
    )
    return re.sub(r'^[^\w]+', '', cleaned, flags=re.UNICODE).strip()


def _layer_group_sort_key(layer_group):
    """Orden de los grupos en los formularios de proyecto; sin título, usa el nombre."""
    return _sort_key_no_accents(layer_group.get('title') or layer_group.get('name') or '')


def not_found_view(request):
    return render(request, '404.html', {}, status=404)

def forbidden_view(request):
    return render(request, 'illegal_operation.html', {}, status=403)

def _home_edit_rights(request):
    """
    Qué puede editar el usuario desde el inicio (lápiz junto a «Abrir»). Mismas
    reglas que las vistas de edición, que además llevan @staff_required:
    proyectos = Project.can_manage, aplicaciones = superusuario o autor,
    cuadros de mando = Panel.can_manage. Los roles se piden una sola vez.
    Devuelve None si no puede editar nada.
    """
    user = request.user
    if not user.is_authenticated or not user.is_staff:
        return None
    if user.is_superuser:
        return {'all': True, 'username': user.username, 'roles': [], 'projects': set()}
    try:
        roles = list(auth_backend.get_roles(request))
    except Exception:
        logger.exception('home: no se pudieron obtener los roles para el lápiz de edición')
        roles = []
    managed = set(ProjectRole.objects.filter(
        permission=ProjectRole.PERM_MANAGE, role__in=roles
    ).values_list('project_id', flat=True)) if roles else set()
    return {'all': False, 'username': user.username, 'roles': roles, 'projects': managed}


def _home_project_edit_url(rights, project):
    if rights and (rights['all'] or project.created_by == rights['username'] or project.id in rights['projects']):
        return reverse('project_update', args=[project.id])
    return ''


def _home_app_edit_url(rights, app):
    if rights and (rights['all'] or app.created_by == rights['username']):
        return reverse('application_update', args=[app.id])
    return ''


def _home_panel_edit_urls(rights, panel_items):
    """Añade edit_url a las tarjetas de cuadros de mando (gvsigol_plugin_panels)."""
    if not panel_items:
        return
    for item in panel_items:
        item.setdefault('edit_url', '')
    if not rights:
        return
    try:
        from gvsigol_plugin_panels.models import Panel, PanelRole
        ids = [item['id'] for item in panel_items]
        editable = set()
        for panel in Panel.objects.filter(id__in=ids).select_related('project'):
            if (rights['all'] or panel.created_by == rights['username']
                    or (panel.project_id and (panel.project.created_by == rights['username']
                                              or panel.project_id in rights['projects']))):
                editable.add(panel.id)
        if rights['roles']:
            editable.update(PanelRole.objects.filter(
                panel_id__in=ids, permission=PanelRole.PERM_MANAGE, role__in=rights['roles']
            ).values_list('panel_id', flat=True))
        for item in panel_items:
            if item['id'] in editable:
                item['edit_url'] = reverse('panels_dashboard_update', args=[item['id']])
    except Exception:
        logger.exception('home: no se pudo calcular la edición de los cuadros de mando')


@login_required()
def home(request):
    hidden_prefix = getattr(settings, 'UI_HIDEN_PROJECTS_PREFIX', '')
    edit_rights = _home_edit_rights(request)
    projects = []
    public_projects = []
    if request.user.is_superuser:
        query = Project.objects.filter(expiration_date__gte=datetime.datetime.now()) | Project.objects.filter(expiration_date=None)
    else:
        query = get_user_projects(request)
    for p in query.order_by('title'):
        if hidden_prefix and p.name.startswith(hidden_prefix):
            continue
        image = p.image_url
        project = {}
        project['id'] = p.id
        project['name'] = p.name
        project['title'] = p.title
        project['description'] = p.description
        project['image'] = unquote(image)
        project['url'] = p.url
        project['edit_url'] = _home_project_edit_url(edit_rights, p)

        if p.is_public:
            project['item_type'] = 'public'
            public_projects.append(project)
        else:
            project['item_type'] = 'private'
            projects.append(project)

    applications = []
    if request.user.is_superuser:
        apps_query = Application.objects.all()
    else:
        apps_query = get_user_applications(request)
    for app in apps_query.order_by('title'):
        if hidden_prefix and app.name.startswith(hidden_prefix):
            continue
        applications.append({
            'id': app.id,
            'name': app.name,
            'title': app.title or app.name,
            'description': app.description or '',
            'image': app.image_url,
            'url': app.absurl,
            'item_type': 'app',
            'edit_url': _home_app_edit_url(edit_rights, app),
        })

    panels = []
    if 'gvsigol_plugin_panels' in settings.INSTALLED_APPS:
        from gvsigol_plugin_panels.utils import home_panel_items
        panels = home_panel_items(request)
        _home_panel_edit_urls(edit_rights, panels)

    # Publicaciones insertables (plugin_publish): las que el usuario gestiona, con su propio filtro.
    # Un fallo del plugin no puede dejar sin home a nadie.
    publications = []
    if 'gvsigol_plugin_publish' in settings.INSTALLED_APPS:
        try:
            from gvsigol_plugin_publish.home import home_publication_items
            publications = home_publication_items(request)
        except Exception:
            logger.exception('home: no se pudieron cargar las publicaciones')
            publications = []

    order_type = UserHomeOrder.ORDER_ALPHA
    all_items_ordered = None
    editing_scope = 'my_order'  # 'global' | 'my_order'; only superuser can use 'global'

    global_order = UserHomeOrder.objects.filter(user__isnull=True).first()
    user_order = UserHomeOrder.objects.filter(user=request.user).first()

    if request.user.is_superuser:
        scope = request.GET.get('scope') or ('my_order' if user_order else 'global')
        if scope not in ('global', 'my_order'):
            scope = 'my_order'
        editing_scope = scope
    else:
        scope = 'my_order'
    saved_order = global_order if scope == 'global' else (user_order or global_order)
    if saved_order:
        order_type = saved_order.order_type
    if order_type == UserHomeOrder.ORDER_MANUAL and saved_order and saved_order.order_data:
        try:
            order_list = json.loads(saved_order.order_data)
            lookup = {}
            for p in projects:
                lookup[('private', p['id'])] = p
            for p in public_projects:
                lookup[('public', p['id'])] = p
            for a in applications:
                lookup[('app', a['id'])] = a
            for panel_item in panels:
                lookup[('panel', panel_item['id'])] = panel_item
            for publication_item in publications:
                lookup[('publication', publication_item['id'])] = publication_item
            seen = set()
            all_items_ordered = []
            for entry in order_list:
                key = (entry['type'], entry['id'])
                if key in lookup and key not in seen:
                    all_items_ordered.append(lookup[key])
                    seen.add(key)
            # append new items not yet in saved order
            for key, item in lookup.items():
                if key not in seen:
                    all_items_ordered.append(item)
        except Exception:
            all_items_ordered = None
    elif order_type == UserHomeOrder.ORDER_ALPHA:
        all_items_ordered = (list(projects) + list(public_projects) + list(applications) + list(panels)
                             + list(publications))
        all_items_ordered.sort(key=lambda item: _sort_key_no_accents(item.get('title') or item.get('name') or ''))

    manage_passwords_url = getattr(settings, 'MANAGE_PASSWORD_URL', None)
    if settings.AUTH_DASHBOARD_UI:        
        if 'AD' in settings.GVSIGOL_LDAP and settings.GVSIGOL_LDAP['AD']:
            allow_password_update = False
        else:
            allow_password_update = True
    else:
        allow_password_update = (manage_passwords_url is not None)
    if settings.USE_SPA_PROJECT_LINKS:
        useClassicViewer = False
    else:
        useClassicViewer = True

    return render(request, 'home.html', {
        'projects': projects,
        'public_projects': public_projects,
        'applications': applications,
        'panels': panels,
        'publications': publications,
        'all_items_ordered': all_items_ordered,
        'order_type': order_type,
        'editing_scope': editing_scope,
        'allow_password_update': allow_password_update,
        'manage_passwords_url': manage_passwords_url,
        'use_classic_viewer': useClassicViewer,
        'has_hidden_items': bool(hidden_prefix),
        'hidden_prefix': hidden_prefix,
    })


@login_required()
def home_order_get(request):
    scope = request.GET.get('scope', 'my_order')
    if scope == 'global' and not request.user.is_superuser:
        scope = 'my_order'
    if scope == 'global' and request.user.is_superuser:
        saved = UserHomeOrder.objects.filter(user__isnull=True).first()
    else:
        saved = UserHomeOrder.objects.filter(user=request.user).first()
        if not saved:
            saved = UserHomeOrder.objects.filter(user__isnull=True).first()
    if saved:
        return JsonResponse({'order_type': saved.order_type, 'order_data': saved.order_data or '[]'})
    return JsonResponse({'order_type': UserHomeOrder.ORDER_ALPHA, 'order_data': '[]'})


@login_required()
def home_order_save(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'POST required'}, status=405)
    try:
        body = json.loads(request.body)
        order_type = body.get('order_type', UserHomeOrder.ORDER_ALPHA)
        order_data = body.get('order_data', [])
        scope = body.get('scope', 'my_order')
        if order_type not in (UserHomeOrder.ORDER_ALPHA, UserHomeOrder.ORDER_MANUAL):
            return JsonResponse({'success': False, 'error': 'Invalid order_type'}, status=400)
        if scope == 'global' and request.user.is_superuser:
            obj, _ = UserHomeOrder.objects.get_or_create(user=None, defaults={'order_type': order_type, 'order_data': json.dumps(order_data)})
        else:
            obj, _ = UserHomeOrder.objects.get_or_create(user=request.user)
        obj.order_type = order_type
        obj.order_data = json.dumps(order_data)
        obj.save()
        return JsonResponse({'success': True})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


@login_required()
def home_hidden_items(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponseForbidden()
    hidden_prefix = getattr(settings, 'UI_HIDEN_PROJECTS_PREFIX', '')
    if not hidden_prefix:
        return JsonResponse({'items': []})

    edit_rights = _home_edit_rights(request)
    items = []
    if request.user.is_superuser:
        proj_query = Project.objects.filter(
            expiration_date__gte=datetime.datetime.now()
        ) | Project.objects.filter(expiration_date=None)
    else:
        proj_query = get_user_projects(request)
    for p in proj_query.filter(name__startswith=hidden_prefix).order_by('title'):
        items.append({
            'id': p.id,
            'name': p.name,
            'title': p.title,
            'description': p.description or '',
            'image': unquote(p.image_url),
            'url': p.url,
            'item_type': 'public' if p.is_public else 'private',
            'edit_url': _home_project_edit_url(edit_rights, p),
        })

    if request.user.is_superuser:
        apps_query = Application.objects.filter(name__startswith=hidden_prefix)
    else:
        apps_query = get_user_applications(request).filter(name__startswith=hidden_prefix)
    for app in apps_query.order_by('title'):
        items.append({
            'id': app.id,
            'name': app.name,
            'title': app.title or app.name,
            'description': app.description or '',
            'image': app.image_url,
            'url': app.absurl,
            'item_type': 'app',
            'edit_url': _home_app_edit_url(edit_rights, app),
        })

    return JsonResponse({'items': items})


@login_required()
@staff_required
def project_list(request):

    project_list_qs = None
    if request.user.is_superuser:
        project_list_qs = Project.objects.all()
    else:
        project_list_qs = get_user_projects(request, permissions=[ProjectRole.PERM_READ, ProjectRole.PERM_MANAGE])

    # Aplicar búsqueda si se proporciona el parámetro 'search'
    search_query = request.GET.get('search', '').strip()
    if search_query:
        project_list_qs = project_list_qs.filter(
            Q(name__icontains=search_query) |
            Q(title__icontains=search_query) |
            Q(description__icontains=search_query)
        )

    # Paginar antes de construir los diccionarios
    page_projects, page_ctx = paginate(
        request,
        project_list_qs,
        default_page_size=10,
        max_page_size=200,
        page_param="page",
        page_size_param="page_size",
    )

    projects = []
    for p in page_projects:
        project = {}
        project['id'] = p.id
        project['name'] = p.name
        project['title'] = p.title
        project['description'] = p.description
        project['is_public'] = p.is_public
        project['listed'] = p.listed
        can_manage = 'true' if p.can_manage(request) else 'false'
        project['can_manage'] = can_manage
        project['can_delete'] = 'true' if _can_delete_project(request.user, p) else 'false'
        projects.append(project)

    # temporalmente mostramos todos los proyectos ignorando VIEWER_UI_CHOICES para poder comparar
    #show_bootstrap_project_links = Project.BOOTSTRAP_UI in settings.VIEWER_UI_CHOICES
    #show_spa_project_links = Project.REACT_SPA_UI in settings.VIEWER_UI_CHOICES
    show_bootstrap_project_links = True
    show_spa_project_links = True
    
    frontend_base_url = settings.FRONTEND_BASE_URL.rstrip('/')

    response = {
        'projects': projects,
        'servers': Server.objects.all().order_by('-default'),
        'frontend_base_url': frontend_base_url,
        'SHOW_SPA_PROJECT_LINKS': show_spa_project_links,
        'SHOW_BOOTSTRAP_PROJECT_LINKS': show_bootstrap_project_links,
        'request': request,
        'search_query': search_query,
        **page_ctx,  # Agrega paginator/page_obj/page_size/etc al template
    }
    return render(request, 'project_list.html', response)


@login_required()
@staff_required
def project_package_export_preflight(request, pid):
    """JSON inventory for export wizard (foreign layers, permissions prompt)."""
    from django.http import JsonResponse
    from gvsigol_core.project_package.connection_utils import analyze_project_layers

    try:
        project = Project.objects.get(id=int(pid))
    except Project.DoesNotExist:
        return JsonResponse({'ok': False, 'error': 'not_found'}, status=404)
    if not project.can_manage(request):
        return JsonResponse({'ok': False, 'error': 'forbidden'}, status=403)
    return JsonResponse({'ok': True, **analyze_project_layers(project)})


@login_required()
@staff_required
@require_http_methods(['GET', 'POST'])
def project_package_export(request, pid):
    """
    ZIP export (async): creates a ProjectPackageExportJob, fires the Celery task and
    redirects to the status/progress page. The user downloads the ZIP from there.

    POST accepts export_permissions and layer_vector_mode_<layer_id> fields from the wizard.
    """
    from gvsigol_core.models import ProjectPackageExportJob
    from gvsigol_core.project_package.tasks import export_project_task

    try:
        project = Project.objects.get(id=int(pid))
    except Project.DoesNotExist:
        messages.error(request, _('Operation not allowed on this project.'))
        return redirect('project_list')
    if not project.can_manage(request):
        messages.error(request, _('Operation not allowed on this project.'))
        return redirect('project_list')

    export_options = {}
    if request.method == 'POST':
        export_options['export_permissions'] = bool(request.POST.get('export_permissions'))
        export_options['include_raster_sidecars'] = bool(request.POST.get('include_raster_sidecars'))
        export_options['include_tools'] = bool(request.POST.get('include_tools'))
        layer_modes = {}
        for key, val in request.POST.items():
            if key.startswith('layer_vector_mode_') and val in ('embedded', 'definition_only', 'view_sql_definition'):
                lid = key[len('layer_vector_mode_'):]
                layer_modes[lid] = val
        export_options['layer_vector_modes'] = layer_modes

    job = ProjectPackageExportJob.objects.create(
        created_by=request.user.username,
        project_id=project.id,
        project_name=(project.title or project.name)[:200],
        export_options_json=export_options,
    )
    try:
        export_project_task.apply_async(kwargs={
            'export_job_id': str(job.id),
            'pid': pid,
            'export_options': export_options,
            'username': request.user.username,
        })
    except Exception:
        logger.exception('project_package_export: could not enqueue task (job %s)', job.id)
    return redirect('project_package_activity_log')


@login_required()
@staff_required
def export_job_status(request, job_id):
    """Progress page for an async export job."""
    from gvsigol_core.models import ProjectPackageExportJob

    job = get_object_or_404(ProjectPackageExportJob, pk=job_id)
    if job.created_by != request.user.username and not request.user.is_superuser:
        raise PermissionDenied
    return render(request, 'project_package_job_status.html', {
        'job': job,
        'job_type': 'export',
        'status_json_url': reverse('export_job_status_json', kwargs={'job_id': job_id}),
    })


@login_required()
@staff_required
def export_job_status_json(request, job_id):
    """JSON status endpoint polled by the progress page."""
    from django.http import JsonResponse
    from gvsigol_core.models import ProjectPackageExportJob

    job = get_object_or_404(ProjectPackageExportJob, pk=job_id)
    if job.created_by != request.user.username and not request.user.is_superuser:
        return JsonResponse({'error': 'forbidden'}, status=403)

    summary = job.summary_json or {}
    export_errors = summary.get('export_errors') or []
    data = {
        'status': job.status,
        'project_name': job.project_name,
        'export_errors': export_errors,
    }
    if job.status == ProjectPackageExportJob.ST_DONE:
        data['download_url'] = reverse('export_job_download', kwargs={'job_id': job_id})
        data['zip_filename'] = job.zip_filename
    elif job.status == ProjectPackageExportJob.ST_FAILED:
        data['error'] = summary.get('error', _('Export failed. Check server logs.'))
    return JsonResponse(data)


@login_required()
@staff_required
def export_job_download(request, job_id):
    """Serve the export ZIP once the task is done."""
    from gvsigol_core.models import ProjectPackageExportJob

    job = get_object_or_404(ProjectPackageExportJob, pk=job_id)
    if job.created_by != request.user.username and not request.user.is_superuser:
        raise PermissionDenied
    if job.status != ProjectPackageExportJob.ST_DONE or not job.zip_path:
        messages.error(request, _('Export is not ready for download.'))
        return redirect('export_job_status', job_id=job_id)
    resp = FileResponse(open(job.zip_path, 'rb'), as_attachment=True, filename=job.zip_filename or 'export.zip')
    resp['Content-Type'] = 'application/zip'
    return resp


@login_required()
@staff_required
def import_job_status(request, job_id):
    """Progress page for an async import job."""
    from gvsigol_core.models import ProjectPackageImportJob

    job = get_object_or_404(ProjectPackageImportJob, pk=job_id)
    if job.created_by != request.user.username and not request.user.is_superuser:
        raise PermissionDenied
    return render(request, 'project_package_job_status.html', {
        'job': job,
        'job_type': 'import',
        'status_json_url': reverse('import_job_status_json', kwargs={'job_id': job_id}),
    })


@login_required()
@staff_required
def import_job_status_json(request, job_id):
    """JSON status endpoint polled by the progress page for an import job."""
    from django.http import JsonResponse
    from gvsigol_core.models import ProjectPackageImportJob

    job = get_object_or_404(ProjectPackageImportJob, pk=job_id)
    if job.created_by != request.user.username and not request.user.is_superuser:
        return JsonResponse({'error': 'forbidden'}, status=403)

    summary = job.summary_json or {}
    status = job.status
    data = {
        'status': status,
        'project_name': (job.manifest_json or {}).get('project_name', ''),
    }
    if status == ProjectPackageImportJob.ST_COMMITTED:
        data['status'] = 'done'
        data['result_url'] = reverse('project_package_import_result', kwargs={'job_id': job_id})
        if summary.get('skipped_layers'):
            data['warning'] = str(_('Project imported with warnings. Some layers were skipped — see the import report.'))
    elif status == ProjectPackageImportJob.ST_FAILED:
        # El error puede venir de la validación (summary.error), de la tarea
        # (summary.errors) o del informe de commit_job (fila fatal).
        fatal = next(
            (r for r in reversed(job.report_json or []) if isinstance(r, dict) and r.get('fatal')),
            {},
        )
        error = summary.get('error') or next(iter(summary.get('errors') or []), None) or fatal.get('error')
        data['cancelled'] = bool(summary.get('cancelled') or fatal.get('cancelled'))
        if data['cancelled']:
            error = str(_('Import cancelled by the user. Everything it had created has been undone.'))
        data['error'] = error or str(_('Import failed. Check server logs.'))
    elif status == ProjectPackageImportJob.ST_RUNNING and (job.wizard_json or {}).get('cancel_requested'):
        data['cancel_requested'] = True
    return JsonResponse(data)


@login_required()
@staff_required
def activity_log_inprogress_json(request):
    """
    AJAX endpoint that returns current in-progress export/import jobs with Celery progress.
    Used by the activity log page for non-flickering live updates.
    """
    from django.http import JsonResponse
    from gvsigol_core.models import ProjectPackageImportJob

    def _celery_progress(celery_task_id):
        """Read percent/step from Celery result backend if available."""
        if not celery_task_id:
            return None, None
        try:
            from celery.result import AsyncResult
            result = AsyncResult(celery_task_id)
            if result.state == 'PROGRESS':
                meta = result.info or {}
                return meta.get('percent'), meta.get('step', '')
            if result.state == 'SUCCESS':
                return 100, 'done'
        except Exception:
            pass
        return None, None

    try:
        from gvsigol_core.project_package.activity_log import reap_stale_jobs

        reap_stale_jobs()
    except Exception:
        logger.exception('activity_log_inprogress_json: reap_stale_jobs')

    export_jobs, import_jobs = _package_jobs_in_progress(request.user)
    exports = []
    for job in export_jobs:
        percent, step = _celery_progress(job.celery_task_id)
        exports.append({
            'id': str(job.id),
            'status': job.status,
            'project_name': job.project_name or '\u2014',
            'created_at': job.created_at.strftime('%Y-%m-%d %H:%M'),
            'percent': percent,
            'step': step or '',
        })

    imports = []
    for job in import_jobs:
        if job.status == ProjectPackageImportJob.ST_PREFLIGHT_OK:
            continue  # espera al usuario en el asistente: no cambia sola
        percent, step = _celery_progress(job.celery_task_id) if job.status == ProjectPackageImportJob.ST_RUNNING else (None, None)
        project_name = ''
        if job.manifest_json:
            project_name = (job.manifest_json.get('source_project_name') or '')
        imports.append({
            'id': str(job.id),
            'status': job.status,
            'project_name': project_name or '\u2014',
            'created_at': job.created_at.strftime('%Y-%m-%d %H:%M'),
            'percent': percent,
            'step': step or '',
        })

    return JsonResponse({
        'exports': exports,
        'imports': imports,
        'has_in_progress': bool(exports or imports),
    })


@login_required()
@staff_required
@require_http_methods(['POST'])
def cancel_package_job(request, job_type, job_id):
    """Cancela un trabajo de exportación o importación.

    En curso: se pide la cancelación y la tarea la atiende entre capas (la
    importación deshace todo lo creado y queda como fallida al terminar).
    Si la tarea no está viva (worker reiniciado, cola perdida) o se pulsa por
    segunda vez, se marca como fallida directamente.
    """
    from gvsigol_core.models import ProjectPackageExportJob, ProjectPackageImportJob

    def _task_alive(task_id):
        if not task_id or task_id == 'preflight':
            return False
        try:
            from celery.result import AsyncResult

            return AsyncResult(task_id).state in ('STARTED', 'PROGRESS')
        except Exception:
            return False

    def _revoke(task_id):
        if task_id and task_id != 'preflight':
            try:
                from gvsigol.celery import app as celery_app

                celery_app.control.revoke(task_id)
            except Exception:
                logger.warning('cancel_package_job: could not revoke %s', task_id, exc_info=True)

    cancelled_msg = 'Cancelled by user'
    if job_type == 'export':
        job = get_object_or_404(ProjectPackageExportJob, pk=job_id)
        if job.created_by != request.user.username and not request.user.is_superuser:
            raise PermissionDenied
        opts = dict(job.export_options_json or {}) if isinstance(job.export_options_json, dict) else {}
        if job.status == ProjectPackageExportJob.ST_RUNNING and not opts.get('cancel_requested') and _task_alive(job.celery_task_id):
            opts['cancel_requested'] = True
            ProjectPackageExportJob.objects.filter(pk=job.pk).update(export_options_json=opts)
            messages.info(request, _('Cancellation requested. The export will stop shortly.'))
        elif job.status in (ProjectPackageExportJob.ST_PENDING, ProjectPackageExportJob.ST_RUNNING):
            _revoke(job.celery_task_id)
            opts['cancel_requested'] = True  # por si la tarea seguía viva
            ProjectPackageExportJob.objects.filter(pk=job.pk).update(
                status=ProjectPackageExportJob.ST_FAILED,
                export_options_json=opts,
                summary_json={**(job.summary_json or {}), 'status': 'failed', 'error': cancelled_msg, 'cancelled': True},
            )
            if job.zip_path and os.path.isfile(job.zip_path):
                try:
                    os.remove(job.zip_path)
                except OSError:
                    pass
            try:
                from gvsigol_core.project_package.activity_log import OUTCOME_CANCELLED, record_export_failure

                job.refresh_from_db()
                record_export_failure(job, cancelled_msg, outcome=OUTCOME_CANCELLED)
            except Exception:
                logger.exception('cancel_package_job: could not record the cancelled export')
    elif job_type == 'import':
        job = get_object_or_404(ProjectPackageImportJob, pk=job_id)
        if job.created_by != request.user.username and not request.user.is_superuser:
            raise PermissionDenied
        wiz = dict(job.wizard_json or {}) if isinstance(job.wizard_json, dict) else {}
        if job.status == ProjectPackageImportJob.ST_RUNNING and not wiz.get('cancel_requested') and _task_alive(job.celery_task_id):
            wiz['cancel_requested'] = True
            ProjectPackageImportJob.objects.filter(pk=job.pk).update(wizard_json=wiz)
            messages.info(request, _('Cancellation requested. Everything imported so far will be undone.'))
        elif job.status in (
            ProjectPackageImportJob.ST_DRAFT,
            ProjectPackageImportJob.ST_PREFLIGHT_OK,
            ProjectPackageImportJob.ST_RUNNING,
        ):
            if job.status == ProjectPackageImportJob.ST_RUNNING:
                _revoke(job.celery_task_id)
            # cancel_requested también: si la tarea seguía viva, se detiene y deshace.
            wiz['cancel_requested'] = True
            was_launched = job.status == ProjectPackageImportJob.ST_RUNNING
            ProjectPackageImportJob.objects.filter(pk=job.pk).update(
                status=ProjectPackageImportJob.ST_FAILED,
                wizard_json=wiz,
                summary_json={**(job.summary_json or {}), 'status': 'failed', 'error': cancelled_msg, 'cancelled': True},
            )
            # Al historial solo las importaciones lanzadas; descartar un paquete en
            # el asistente no es una operación.
            if was_launched:
                try:
                    from gvsigol_core.project_package.activity_log import (
                        OUTCOME_CANCELLED, record_failed_import_activity,
                    )

                    job.refresh_from_db()
                    record_failed_import_activity(job, cancelled_msg, outcome=OUTCOME_CANCELLED)
                except Exception:
                    logger.exception('cancel_package_job: could not record the cancelled import')
    return redirect('project_package_activity_log')


@login_required()
@staff_required
@require_http_methods(['GET', 'POST'])
def project_package_import(request):
    """
    Accept ZIP upload, store it, then continue in the import wizard (preflight + commit).
    """
    from gvsigol_core.models import ProjectPackageImportJob

    if request.method == 'POST':
        from gvsigol_core.project_package.safety import max_upload_bytes, private_storage_dir

        package = request.FILES.get('package')
        if not package:
            messages.error(request, _('No package file was selected.'))
            return redirect('project_list')
        limit = max_upload_bytes()
        if limit and package.size > limit:
            messages.error(
                request,
                _('The package is too large (%(size)d MB). The maximum allowed is %(limit)d MB.')
                % {'size': package.size // (1024 * 1024), 'limit': limit // (1024 * 1024)},
            )
            return redirect('project_list')
        # Carpeta privada (MEDIA_ROOT/restricted): Apache no sirve los ZIP subidos.
        incoming = private_storage_dir('incoming')
        job_id = uuid.uuid4()
        dest = os.path.join(incoming, str(job_id) + '.zip')
        try:
            with open(dest, 'wb') as out:
                for chunk in package.chunks():
                    out.write(chunk)
        except Exception:
            logger.exception('project_package_import save failed')
            messages.error(request, _('Could not store the package file.'))
            return redirect('project_list')
        try:
            ProjectPackageImportJob.objects.create(
                id=job_id,
                zip_path=dest,
                created_by=request.user.username,
                status=ProjectPackageImportJob.ST_DRAFT,
            )
        except (ProgrammingError, OperationalError):
            logger.exception('project_package_import: ProjectPackageImportJob table missing?')
            try:
                os.unlink(dest)
            except OSError:
                pass
            messages.error(
                request,
                _(
                    'Project package import is not set up in the database. '
                    'Run migrations on the server (for example: python manage.py migrate gvsigol_core).'
                ),
            )
            return redirect('project_list')
        return redirect('project_package_import_wizard', job_id=job_id)
    return redirect('project_list')


def _package_user_can_use_connection(user, connection):
    """Una conexión de BD se puede elegir si el usuario puede usar algún almacén suyo.

    Las conexiones no tienen permisos propios; sin esta comprobación un usuario
    staff podría importar capas (y crear vistas) en cualquier base de datos.
    """
    from gvsigol_services.models import Datastore
    from gvsigol_services.utils import can_use_datastore

    if user.is_superuser:
        return True
    for ds in Datastore.objects.filter(connection=connection):
        if can_use_datastore(user, ds):
            return True
    return False


def _package_validate_import_targets(user, server_id, wiz):
    """Errores de los almacenes y conexiones elegidos en el asistente (lista vacía si todo bien)."""
    from gvsigol_services.models import Connection, Datastore
    from gvsigol_services.utils import can_use_datastore

    errors = []
    ds_ids = list((wiz.get('local_datastore_overrides') or {}).values())
    ds_ids += list((wiz.get('gpkg_foreign_datastores') or {}).values())
    for ds_id in set(ds_ids):
        ds = Datastore.objects.select_related('workspace').filter(id=ds_id).first()
        if ds is None or ds.workspace.server_id != server_id:
            errors.append(_('The selected datastore does not exist on the target server.'))
        elif not can_use_datastore(user, ds):
            errors.append(
                _('You are not allowed to use the datastore "%(ws)s / %(ds)s".')
                % {'ws': ds.workspace.name, 'ds': ds.name}
            )
    for conn_id in set((wiz.get('foreign_connection_map') or {}).values()):
        conn = Connection.objects.filter(id=conn_id).first()
        if conn is None:
            errors.append(_('The selected database connection does not exist.'))
        elif not _package_user_can_use_connection(user, conn):
            errors.append(
                _('You are not allowed to use the database connection "%(name)s".') % {'name': conn.name}
            )
    return errors


def _parse_import_wizard_post(request):
    """Opciones del asistente de importación a partir del formulario.

    Devuelve (wiz, []) o (None, [errores]). La usan la vista previa y el
    lanzamiento, para que lo que se revisa sea exactamente lo que se importa.
    """
    try:
        target_server_id = int(request.POST.get('target_server'))
        Server.objects.get(id=target_server_id)
    except (TypeError, ValueError, Server.DoesNotExist):
        return None, [_('Select a valid target server.')]
    wiz = {
        'target_server_id': target_server_id,
    }
    foreign_connection_map = {}
    for key in request.POST:
        if not key.startswith('foreign_connection_'):
            continue
        ck = key[len('foreign_connection_'):]
        # Several rows can share the same connection_key; ignore empties.
        for val in request.POST.getlist(key):
            if not val:
                continue
            try:
                foreign_connection_map[ck] = int(val)
                break
            except (TypeError, ValueError):
                pass
    if foreign_connection_map:
        wiz['foreign_connection_map'] = foreign_connection_map
    gpkg_foreign_datastores = {}
    for key in request.POST:
        if not key.startswith('gpkg_datastore_'):
            continue
        ck = key[len('gpkg_datastore_'):]
        # Multiple rows share the same name per connection_key; empty values
        # from skipped/unconfigured rows must not overwrite a real choice.
        for val in request.POST.getlist(key):
            if not val:
                continue
            try:
                gpkg_foreign_datastores[ck] = int(val)
                break
            except (TypeError, ValueError):
                pass
    if gpkg_foreign_datastores:
        wiz['gpkg_foreign_datastores'] = gpkg_foreign_datastores
    skip_foreign_connections = []
    for key, val in request.POST.items():
        if key.startswith('skip_foreign_connection_') and val:
            skip_foreign_connections.append(key[len('skip_foreign_connection_'):])
    if skip_foreign_connections:
        wiz['skip_foreign_connection_keys'] = skip_foreign_connections
    skip_definition_layers = []
    for key, val in request.POST.items():
        if key.startswith('skip_definition_layer_') and val:
            skip_definition_layers.append(key[len('skip_definition_layer_'):])
    if skip_definition_layers:
        wiz['skip_definition_layer_export_ids'] = skip_definition_layers
    skip_gpkg_connections = []
    for key, val in request.POST.items():
        if key.startswith('skip_gpkg_connection_') and val:
            skip_gpkg_connections.append(key[len('skip_gpkg_connection_'):])
    if skip_gpkg_connections:
        wiz['skip_gpkg_connection_keys'] = skip_gpkg_connections
    skip_gpkg_layers = []
    for key, val in request.POST.items():
        if key.startswith('skip_gpkg_layer_') and val:
            skip_gpkg_layers.append(key[len('skip_gpkg_layer_'):])
    if skip_gpkg_layers:
        wiz['skip_gpkg_layer_export_ids'] = skip_gpkg_layers
    skip_rasters = []
    for key, val in request.POST.items():
        if key.startswith('skip_raster_') and val:
            skip_rasters.append(key[len('skip_raster_'):])
    if skip_rasters:
        wiz['skip_raster_export_ids'] = skip_rasters
    skip_externals = []
    for key, val in request.POST.items():
        if key.startswith('skip_external_') and val:
            skip_externals.append(key[len('skip_external_'):])
    if skip_externals:
        wiz['skip_external_export_ids'] = skip_externals
    skip_view_layers = []
    for key, val in request.POST.items():
        if key.startswith('skip_view_layer_') and val:
            skip_view_layers.append(key[len('skip_view_layer_'):])
    if skip_view_layers:
        wiz['skip_view_layer_export_ids'] = skip_view_layers
    skip_model_public = []
    for key, val in request.POST.items():
        if key.startswith('skip_model_public_') and val:
            skip_model_public.append(key[len('skip_model_public_'):])
    if skip_model_public:
        wiz['skip_model_public_export_ids'] = skip_model_public
    # Vaciar tablas existentes del destino: solo superusuarios.
    truncate_model_layers = []
    for key, val in request.POST.items():
        if request.user.is_superuser and key.startswith('truncate_model_layer_') and val:
            truncate_model_layers.append(key[len('truncate_model_layer_'):])
    if truncate_model_layers:
        wiz['truncate_model_layer_export_ids'] = truncate_model_layers
    skip_wms_cascading = []
    for key, val in request.POST.items():
        if key.startswith('skip_wms_cascading_') and val:
            skip_wms_cascading.append(key[len('skip_wms_cascading_'):])
    if skip_wms_cascading:
        wiz['skip_wms_cascading_export_ids'] = skip_wms_cascading
    # Editar el SQL de las vistas solo lo puede hacer un superusuario: se
    # ejecuta en la BD de destino. Para el resto se usa el SQL del paquete
    # (el formulario siempre envía el texto original en un campo oculto).
    view_sql_overrides = {}
    if request.user.is_superuser:
        from gvsigol_core.project_package.safety import PackageSecurityError, validate_view_sql

        sql_errors = []
        for key, val in request.POST.items():
            if key.startswith('view_sql_') and val.strip():
                eid = key[len('view_sql_'):]
                try:
                    view_sql_overrides[eid] = validate_view_sql(val)
                except PackageSecurityError as ex:
                    sql_errors.append(str(ex))
        if sql_errors:
            return None, [
                _('The SQL of a view is not a single read-only query: %(errors)s')
                % {'errors': ', '.join(sql_errors)}
            ]
    if view_sql_overrides:
        wiz['view_sql_overrides'] = view_sql_overrides
    # Target datastore overrides for local GPKG layers and SQL views
    local_ds_overrides = {}
    for key, val in request.POST.items():
        if key.startswith('local_ds_') and val:
            eid = key[len('local_ds_'):]
            try:
                local_ds_overrides[eid] = int(val)
            except (TypeError, ValueError):
                pass
    if local_ds_overrides:
        wiz['local_datastore_overrides'] = local_ds_overrides
    # Si falla una capa: deshacer todo (por defecto) o seguir sin ella.
    wiz['on_layer_error'] = 'continue' if request.POST.get('on_layer_error') == 'continue' else 'rollback'
    # Permisos: importar o no y a qué rol del destino va cada rol del paquete.
    if request.POST.get('permissions_section'):
        from gvsigol_auth.models import Role as AuthRole

        wiz['import_permissions'] = bool(request.POST.get('import_permissions'))
        role_map = {}
        role_errors = []
        for key, src in request.POST.items():
            if not key.startswith('role_src_'):
                continue
            dst = (request.POST.get('role_dst_' + key[len('role_src_'):]) or '').strip()
            if dst == '__discard__':
                role_map[src] = ''
            elif dst and dst != src:
                if AuthRole.objects.filter(name=dst).exists():
                    role_map[src] = dst
                else:
                    role_errors.append(dst)
        if role_errors:
            return None, [
                _('These roles do not exist on this server: %(roles)s') % {'roles': ', '.join(role_errors)}
            ]
        if role_map:
            wiz['role_map'] = role_map
    target_errors = _package_validate_import_targets(request.user, target_server_id, wiz)
    if target_errors:
        return None, target_errors
    on = (request.POST.get('override_project_name') or '').strip()
    if on:
        wiz['override_project_name'] = on
    ot = (request.POST.get('override_project_title') or '').strip()
    if ot:
        wiz['override_project_title'] = ot
    return wiz, []


@login_required()
@staff_required
@require_http_methods(['GET', 'POST'])
def project_package_import_wizard(request, job_id):
    from gvsigol_core.project_package.import_service import preflight_job
    from gvsigol_core.models import ProjectPackageImportJob

    job = get_object_or_404(ProjectPackageImportJob, pk=job_id)
    if job.created_by != request.user.username and not request.user.is_superuser:
        raise PermissionDenied

    if request.method == 'POST':
        from django.http import JsonResponse

        is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest'

        def _wizard_errors(errors):
            # El asistente envía el formulario con fetch: los errores vuelven en
            # JSON y se muestran en la página sin perder lo elegido.
            if is_ajax:
                return JsonResponse({'ok': False, 'errors': [str(e) for e in errors]}, status=400)
            for err in errors:
                messages.error(request, err)
            return redirect('project_package_import_wizard', job_id=job.id)

        launchable = (ProjectPackageImportJob.ST_PREFLIGHT_OK, ProjectPackageImportJob.ST_FAILED)
        if job.status not in launchable or not job.extract_dir:
            return _wizard_errors([
                _('This import has already been launched or its package did not pass validation.')
            ])
        wiz, parse_errors = _parse_import_wizard_post(request)
        if parse_errors:
            return _wizard_errors(parse_errors)
        from gvsigol_core.project_package.preview import build_import_preview, find_previous_imports

        if request.POST.get('preview') == '1':
            # Ventana de revisión: ensayo de solo lectura con las opciones elegidas.
            try:
                preview = build_import_preview(job, wiz, request.user)
            except Exception:
                logger.exception('project_package_import_wizard: preview failed (job %s)', job.id)
                return _wizard_errors([_('The import preview could not be prepared.')])
            from django.template.loader import render_to_string

            html = render_to_string(
                'project_package_import_preview.html', {'preview': preview, 'job': job}, request=request,
            )
            return JsonResponse({'ok': True, 'html': html,
                                 'needs_duplicate_confirm': bool(preview['previous_imports'])})
        if find_previous_imports(job) and not request.POST.get('confirm_duplicate'):
            return _wizard_errors([
                _('This package was already imported on this server. Confirm that you want to import it again.')
            ])
        # Se reserva el trabajo de forma atómica: un doble clic o un segundo
        # envío no lanza otra importación del mismo paquete.
        claimed = ProjectPackageImportJob.objects.filter(
            pk=job.pk, status__in=launchable,
        ).update(status=ProjectPackageImportJob.ST_RUNNING, wizard_json=wiz)
        if not claimed:
            return _wizard_errors([_('This import has already been launched.')])
        from gvsigol_core.project_package.tasks import import_project_task
        try:
            import_project_task.apply_async(kwargs={'import_job_id': str(job.id)})
        except Exception:
            logger.exception('project_package_import_wizard: could not enqueue task (job %s)', job.id)
            ProjectPackageImportJob.objects.filter(pk=job.pk).update(status=ProjectPackageImportJob.ST_FAILED)
            return _wizard_errors([_('The import could not be queued. Try again later.')])
        if is_ajax:
            return JsonResponse({'ok': True, 'redirect': reverse('project_package_activity_log')})
        return redirect('project_package_activity_log')

    if job.status == ProjectPackageImportJob.ST_DRAFT:
        # La validación (descomprimir y comprobar sumas) va en Celery: con paquetes
        # grandes dentro de la petición daba timeouts. Se encola una sola vez.
        from gvsigol_core.project_package.tasks import preflight_import_task

        claimed = ProjectPackageImportJob.objects.filter(
            pk=job.pk, status=ProjectPackageImportJob.ST_DRAFT, celery_task_id__isnull=True,
        ).update(celery_task_id='preflight')
        if claimed:
            try:
                res = preflight_import_task.apply_async(kwargs={'import_job_id': str(job.id)})
                ProjectPackageImportJob.objects.filter(pk=job.pk).update(celery_task_id=res.id)
            except Exception:
                logger.exception('project_package_import_wizard: could not enqueue preflight (job %s)', job.id)
                ProjectPackageImportJob.objects.filter(pk=job.pk).update(celery_task_id=None)
                # Sin Celery disponible se valida aquí mismo, como antes.
                result = preflight_job(job)
                if not result.get('ok'):
                    messages.error(request, _('Package validation failed: ') + ', '.join(result.get('errors', [])))
        job.refresh_from_db()
    if job.status == ProjectPackageImportJob.ST_DRAFT or (
        job.status == ProjectPackageImportJob.ST_FAILED and not job.extract_dir
    ):
        summary = job.summary_json or {}
        return render(request, 'project_package_import_validating.html', {
            'job': job,
            'failed': job.status == ProjectPackageImportJob.ST_FAILED,
            'errors': summary.get('errors') or ([summary['error']] if summary.get('error') else []),
            'status_json_url': reverse('import_job_status_json', kwargs={'job_id': job.id}),
            'wizard_url': reverse('project_package_import_wizard', kwargs={'job_id': job.id}),
        })

    from gvsigol_services.models import Connection, Datastore

    servers = Server.objects.all().order_by('-default')
    postgis_connections = Connection.objects.filter(type='PostGIS').order_by('name')
    if not request.user.is_superuser:
        postgis_connections = [
            c for c in postgis_connections if _package_user_can_use_connection(request.user, c)
        ]
    package_layout = None
    if job.extract_dir:
        import json
        import os
        from gvsigol_core.project_package.constants import PROJECT_JSON
        from gvsigol_core.project_package.import_service import extract_snapshot_layout

        pj_path = os.path.join(job.extract_dir, PROJECT_JSON.replace('/', os.sep))
        if os.path.isfile(pj_path):
            with open(pj_path, 'r', encoding='utf-8') as f:
                package_layout = extract_snapshot_layout(json.load(f))
    if package_layout is None:
        for row in job.report_json or []:
            if isinstance(row, dict) and 'package_layout' in row:
                package_layout = row['package_layout']
                break
    wizard = job.wizard_json or {}
    foreign_map = wizard.get('foreign_connection_map') or {}
    gpkg_foreign_map = wizard.get('gpkg_foreign_datastores') or {}
    target_server_id = wizard.get('target_server_id')
    if not target_server_id and servers:
        target_server_id = servers[0].id
    server_datastores = []
    foreign_view_datastores = []
    if target_server_id:
        from gvsigol_core.project_package.connection_utils import local_cartodb_datastores_for_server

        server_datastores = local_cartodb_datastores_for_server(target_server_id)
        # Foreign SQL views can target any PostGIS store on the server (incl. external DBs).
        foreign_view_datastores = list(
            Datastore.objects.filter(
                workspace__server_id=int(target_server_id),
                type='v_PostGIS',
            )
            .select_related('workspace', 'connection')
            .order_by('workspace__name', 'name')
        )
        if not request.user.is_superuser:
            from gvsigol_services.utils import can_use_datastore

            server_datastores = [ds for ds in server_datastores if can_use_datastore(request.user, ds)]
            foreign_view_datastores = [
                ds for ds in foreign_view_datastores if can_use_datastore(request.user, ds)
            ]
    import_report_warnings = []
    import_last_error = None
    for row in job.report_json or []:
        if not isinstance(row, dict):
            continue
        if row.get('warning'):
            import_report_warnings.append(row['warning'])
        if row.get('error') and not import_last_error:
            import_last_error = row['error']
        if row.get('fatal') and row.get('error'):
            import_last_error = row['error']

    if package_layout:
        for fc in package_layout.get('foreign_connections') or []:
            ck = fc.get('connection_key')
            if ck:
                fc['selected_connection_id'] = foreign_map.get(ck)
        local_ds_overrides = wizard.get('local_datastore_overrides') or {}
        foreign_ds_lookup = {
            (ds.workspace.name, ds.name): ds.id
            for ds in foreign_view_datastores
        }
        for fl in package_layout.get('foreign_layers') or []:
            ck = fl.get('connection_key')
            if ck:
                fl['selected_connection_id'] = foreign_map.get(ck)
            if fl.get('has_view_sql'):
                eid = fl.get('export_id') or ''
                fl['existing_ds_id'] = foreign_ds_lookup.get(
                    (fl.get('exported_workspace') or '', fl.get('exported_datastore') or '')
                )
                fl['selected_local_ds_id'] = (
                    local_ds_overrides.get(eid) or fl.get('existing_ds_id')
                )
        gpkg_rows = package_layout.get('gpkg_connection_targets') or []
        package_layout['gpkg_local_targets'] = [r for r in gpkg_rows if not r.get('is_foreign_source')]
        package_layout['gpkg_foreign_targets'] = [r for r in gpkg_rows if r.get('is_foreign_source')]
        for row in gpkg_rows:
            ck = row.get('connection_key')
            if ck and row.get('is_foreign_source'):
                row['selected_datastore_id'] = gpkg_foreign_map.get(ck)
        # Propagate selected_datastore_id to individual gpkg_layers entries too,
        # so the inline dropdown in each row can pre-select the right datastore.
        for ly in package_layout.get('gpkg_layers') or []:
            ck = ly.get('connection_key')
            if ck and ly.get('is_foreign_source'):
                ly['selected_datastore_id'] = gpkg_foreign_map.get(ck)

        # For local layers and views: find if the exported workspace/datastore
        # already exists on the target server so the template can pre-select it
        # and warn when it will be newly created.
        ds_lookup = {
            (ds.workspace.name, ds.name): ds.id
            for ds in server_datastores
        }
        for ly in package_layout.get('gpkg_layers') or []:
            if not ly.get('is_foreign_source'):
                eid = ly.get('export_id') or ''
                ly['existing_ds_id'] = ds_lookup.get(
                    (ly.get('exported_workspace', ''), ly.get('exported_datastore', ''))
                )
                ly['selected_local_ds_id'] = local_ds_overrides.get(eid) or ly['existing_ds_id']
        for v in package_layout.get('view_sql_layers') or []:
            eid = v.get('export_id') or ''
            v['existing_ds_id'] = ds_lookup.get(
                (v.get('exported_workspace', ''), v.get('exported_datastore', ''))
            )
            v['selected_local_ds_id'] = local_ds_overrides.get(eid) or v['existing_ds_id']
        # Probe whether model/public tables already exist on the local CartoDB.
        model_rows = package_layout.get('model_public_layers') or []
        if model_rows:
            try:
                from gvsigol_services.models import Datastore
                from gvsigol_core.project_package.connection_utils import (
                    is_foreign_postgis_datastore,
                )
                probe_ds = None
                for ds in server_datastores:
                    if not is_foreign_postgis_datastore(ds):
                        probe_ds = ds
                        break
                if probe_ds is None:
                    probe_ds = Datastore.objects.filter(type='v_PostGIS').first()
                if probe_ds is not None:
                    intro = None
                    try:
                        intro, _params = probe_ds.get_db_connection()  # no usar «_»: es gettext en toda la vista
                        for m in model_rows:
                            tname = (m.get('table_name') or '').strip()
                            m['table_exists'] = bool(
                                tname and intro and intro.object_exists('public', tname)
                            )
                    finally:
                        if intro:
                            try:
                                intro.close()
                            except Exception:
                                pass
                else:
                    for m in model_rows:
                        m['table_exists'] = False
            except Exception:
                logger.exception('model_public table_exists probe failed')
                for m in model_rows:
                    m.setdefault('table_exists', False)
    # Roles del paquete y del servidor para el mapa de permisos.
    package_roles = []
    destination_roles = []
    if package_layout and package_layout.get('package_roles'):
        from gvsigol_auth.models import Role as AuthRole

        destination_roles = list(AuthRole.objects.order_by('name').values_list('name', flat=True))
        existing = set(destination_roles)
        role_map = wizard.get('role_map') or {}
        for name in package_layout['package_roles']:
            package_roles.append({
                'name': name,
                'exists': name in existing,
                'selected': role_map.get(name, name) if role_map.get(name) != '' else '__discard__',
            })
    recent_package_activity = []
    try:
        from gvsigol_core.project_package.activity_log import recent_package_activity as _recent_activity

        recent_package_activity = _recent_activity()
    except Exception:
        logger.exception('recent_package_activity')

    return render(
        request,
        'project_package_import_wizard.html',
        {
            'job': job,
            'servers': servers,
            'postgis_connections': postgis_connections,
            'server_datastores': server_datastores,
            'foreign_view_datastores': foreign_view_datastores,
            'package_layout': package_layout,
            'wizard': wizard,
            'foreign_map': foreign_map,
            'package_roles': package_roles,
            'destination_roles': destination_roles,
            'import_permissions_checked': wizard.get('import_permissions', True),
            'import_report_warnings': import_report_warnings,
            'import_last_error': import_last_error,
            'recent_package_activity': recent_package_activity,
        },
    )


@login_required()
@staff_required
def project_package_import_result(request, job_id):
    """Import outcome: skipped layers, warnings, link to project."""
    from gvsigol_core.models import ProjectPackageImportJob
    from gvsigol_core.project_package.report_summary import summarize_import_report

    job = get_object_or_404(ProjectPackageImportJob, pk=job_id)
    if job.created_by != request.user.username and not request.user.is_superuser:
        raise PermissionDenied

    # Always regenerate from report_json so messages are translated in the
    # request locale.  summary_json was built inside the Celery task which has
    # no user locale, so it would always be in the server's default language.
    summary = summarize_import_report(job.report_json) if job.report_json else (job.summary_json or {})
    project = None
    if job.result_project_id:
        try:
            project = Project.objects.get(pk=job.result_project_id)
        except Project.DoesNotExist:
            project = None

    from gvsigol_core.project_package.report_summary import report_rows

    rows = report_rows(summary)
    return render(
        request,
        'project_package_import_result.html',
        {
            'job': job,
            'summary': summary,
            'project': project,
            'attention_rows': [r for r in rows if r['attention']],
            'layer_rows': [r for r in rows if not r['attention']],
        },
    )


@login_required()
@staff_required
def project_package_import_report_csv(request, job_id):
    """Informe de la importación por elemento, en CSV (lo pendiente de revisar marcado)."""
    import io

    from django.http import HttpResponse

    from gvsigol_core.models import ProjectPackageImportJob
    from gvsigol_core.project_package.report_summary import report_csv, summarize_import_report

    job = get_object_or_404(ProjectPackageImportJob, pk=job_id)
    if job.created_by != request.user.username and not request.user.is_superuser:
        raise PermissionDenied
    summary = summarize_import_report(job.report_json) if job.report_json else (job.summary_json or {})
    buf = io.StringIO()
    report_csv(summary, buf)
    response = HttpResponse(buf.getvalue(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="informe_importacion_%s.csv"' % str(job.id)[:8]
    return response


@login_required()
@staff_required
def project_package_export_result(request, log_id):
    """Export outcome: technical log matching reports/export_log.jsonl in the ZIP."""
    from gvsigol_core.models import ProjectPackageActivityLog

    log_entry = get_object_or_404(
        ProjectPackageActivityLog,
        pk=log_id,
        operation=ProjectPackageActivityLog.OP_EXPORT,
    )
    if log_entry.created_by != request.user.username and not request.user.is_superuser:
        raise PermissionDenied

    summary = log_entry.summary_json or {}
    report_lines = summary.get('report_lines') or []

    project_obj = None
    if log_entry.project_id:
        try:
            project_obj = Project.objects.get(pk=log_entry.project_id)
        except Project.DoesNotExist:
            project_obj = None

    return render(
        request,
        'project_package_export_result.html',
        {
            'log_entry': log_entry,
            'summary': summary,
            'report_lines': report_lines,
            'project': project_obj,
        },
    )


def _package_jobs_in_progress(user):
    """Trabajos de paquetes en curso visibles para el usuario (los suyos, o todos si es superusuario).

    Devuelve (exportaciones, importaciones). Las importaciones que esperan en el
    asistente solo se muestran el primer día: después se consideran abandonadas.
    """
    from datetime import timedelta

    from django.utils import timezone

    from gvsigol_core.models import ProjectPackageExportJob, ProjectPackageImportJob

    exports = ProjectPackageExportJob.objects.filter(
        status__in=[ProjectPackageExportJob.ST_PENDING, ProjectPackageExportJob.ST_RUNNING],
    )
    imports = ProjectPackageImportJob.objects.filter(
        Q(status=ProjectPackageImportJob.ST_RUNNING)
        | Q(status__in=[ProjectPackageImportJob.ST_DRAFT, ProjectPackageImportJob.ST_PREFLIGHT_OK],
            created_at__gte=timezone.now() - timedelta(days=1)),
    )
    if not user.is_superuser:
        exports = exports.filter(created_by=user.username)
        imports = imports.filter(created_by=user.username)
    return list(exports.order_by('-created_at')[:20]), list(imports.order_by('-created_at')[:20])


def _package_activity_filters(request):
    op = request.GET.get('op') or ''
    if op not in ('import', 'export'):
        op = ''
    return {
        'op': op,
        'problems': request.GET.get('status') == 'problems',
        'q': (request.GET.get('q') or '').strip()[:100],
    }


@login_required()
@staff_required
def project_package_activity_log(request):
    """Historial de importaciones y exportaciones, con filtros, y trabajos en curso."""
    from django.core.paginator import Paginator
    from django.db.utils import OperationalError, ProgrammingError

    from gvsigol_core.models import ProjectPackageActivityLog
    from gvsigol_core.project_package.activity_log import (
        RECENT_ACTIVITY_LIMIT, activity_queryset, decorate_rows, reap_stale_jobs,
    )
    from gvsigol_core.project_package.cleanup import retention_days

    try:
        reap_stale_jobs()
    except Exception:
        logger.exception('project_package_activity_log: reap_stale_jobs')

    filters = _package_activity_filters(request)
    migration_missing = False
    report_rows = []
    page = None
    failed_count = 0
    total_count = 0
    try:
        qs = activity_queryset(request.user, operation=filters['op'] or None,
                               problems=filters['problems'], query=filters['q'])
        page = Paginator(qs, RECENT_ACTIVITY_LIMIT).get_page(request.GET.get('page'))
        report_rows = decorate_rows(page.object_list, retention_days=retention_days())
        mine = activity_queryset(request.user)
        total_count = mine.count()
        failed_count = mine.filter(status=ProjectPackageActivityLog.ST_FAILED).count()
    except (ProgrammingError, OperationalError):
        migration_missing = True
    except Exception:
        logger.exception('project_package_activity_log')

    in_progress_exports, in_progress_imports = [], []
    try:
        in_progress_exports, in_progress_imports = _package_jobs_in_progress(request.user)
    except Exception:
        logger.exception('project_package_activity_log: in progress')

    # Se sondea solo lo que cambia solo (validando o importando/exportando); lo
    # que espera en el asistente depende del usuario.
    has_in_progress = bool(in_progress_exports) or any(
        j.status != 'preflight_ok' for j in in_progress_imports
    )
    query_base = urlencode({k: v for k, v in (
        ('op', filters['op']), ('status', 'problems' if filters['problems'] else ''), ('q', filters['q']),
    ) if v})
    return render(
        request,
        'project_package_activity_log.html',
        {
            'report_rows': report_rows,
            'page': page,
            'filters': filters,
            'filtered': bool(filters['op'] or filters['problems'] or filters['q']),
            'query_base': query_base,
            'total_count': total_count,
            'failed_count': failed_count,
            'retention_days': retention_days(),
            'is_superuser': request.user.is_superuser,
            'migration_missing': migration_missing,
            'in_progress_exports': in_progress_exports,
            'in_progress_imports': in_progress_imports,
            'has_in_progress': has_in_progress,
        },
    )


@login_required()
@staff_required
@require_http_methods(['POST'])
def project_package_activity_clear_failed(request):
    """Borra del historial las operaciones fallidas (las propias; todas si es superusuario)."""
    from gvsigol_core.project_package.activity_log import clear_failed_activity

    try:
        count = clear_failed_activity(request.user)
    except Exception:
        logger.exception('project_package_activity_clear_failed')
        messages.error(request, _('The failed operations could not be removed.'))
    else:
        messages.success(request, ngettext(
            '%(count)d failed operation removed from the history.',
            '%(count)d failed operations removed from the history.',
            count,
        ) % {'count': count})
    return redirect('project_package_activity_log')


def _get_prepared_layer_groups(request):
    if request.user.is_superuser:
        layergroups = LayerGroup.objects.exclude(name='__default__')
    else:
        layergroups = services_utils.get_user_layergroups(request, permissions=[LayerGroupRole.PERM_MANAGE, LayerGroupRole.PERM_INCLUDEINPROJECTS]).distinct()
        
    prepared_layer_groups = []
    for lg in layergroups:
        layer_group = {}
        layer_group['id'] = lg.id
        layer_group['name'] = lg.name
        layer_group['title'] = lg.title
        layer_group['layers'] = []
        layers = Layer.objects.filter(layer_group_id=lg.id).order_by('-order', '-id')
        for l in layers:
            layer_group['layers'].append({
                'id': l.id,
                'title': l.title
            })
        prepared_layer_groups.append(layer_group)
    prepared_layer_groups.sort(key=_layer_group_sort_key)
    return prepared_layer_groups


def _posted_selectable_group_ids(post):
    prefix = 'selectable-group-'
    ids = set()
    for key in post:
        if key.startswith(prefix):
            try:
                ids.add(int(key[len(prefix):]))
            except (TypeError, ValueError):
                pass
    return ids


def _layergroup_is_base(layer_group_id, selected_base_group):
    if selected_base_group in (None, ''):
        return False
    try:
        return int(layer_group_id) == int(selected_base_group)
    except (TypeError, ValueError):
        return False


def _notify_project_form_saved(request, project, created):
    """Avisa a los plugins (gvsigol_core.signals.project_form_saved). Un fallo en un plugin no
    impide guardar el proyecto: se registra y se informa al usuario."""
    from gvsigol_core.signals import project_form_saved
    for receiver, result in project_form_saved.send_robust(sender=Project, project=project,
                                                           request=request, created=created):
        if isinstance(result, Exception):
            logger.error('project_form_saved: %s', receiver, exc_info=(type(result), result, result.__traceback__))
            messages.warning(request, _('Some plugin settings of the project could not be saved'))

def _overview_options_from_post(request):
    """
    Opciones del mapa guía enviadas por el formulario del proyecto, como JSON
    normalizado. Devuelve None si el formulario no trae el bloque «Mapa guía»
    (p. ej. una página antigua en caché), para no desactivarlo por error.
    """
    if request.POST.get('overview_options_form') != '1':
        return None
    options = Project.normalize_overview_options({
        'enabled': 'overview_enabled' in request.POST,
        'initial': request.POST.get('overview_initial'),
        'source': request.POST.get('overview_source'),
        'size': request.POST.get('overview_size'),
    })
    return json.dumps(options)

@login_required()
@staff_required
def project_add(request):

    has_geocoding_plugin = False
    if 'gvsigol_plugin_geocoding' in settings.INSTALLED_APPS:
        from gvsigol_plugin_geocoding.models import Provider
        providers = Provider.objects.all()
        has_geocoding_plugin = providers.__len__() > 0

    project_tools = get_available_tools(True, False)
    form = forms.getSupportedSRS()

    if request.method == 'POST':
        name = request.POST.get('project-name')

        name = re.sub(r'[^a-zA-Z0-9_\- ]', r'', name)
        name = re.sub(' ','',name)

        logo_link = request.POST.get('project-logo-link')
        title = request.POST.get('project-title')
        description = request.POST.get('project-description')
        latitude = request.POST.get('center-lat')
        longitude = request.POST.get('center-lon')
        extent = core_utils.get_canonical_epsg3857_extent(request.POST.get('extent'))
        extent4326_minx = request.POST.get('extent4326_minx')
        extent4326_miny = request.POST.get('extent4326_miny')
        extent4326_maxx = request.POST.get('extent4326_maxx')
        extent4326_maxy = request.POST.get('extent4326_maxy')
        zoom = request.POST.get('zoom')
        layer_group_order = request.POST.get('toc_value')
        toc_mode = request.POST.get('toc_mode')
        tools = core_utils.normalize_project_tools_json(request.POST.get('project_tools'))
        expiration_date_utc = request.POST.get('expiration_date_utc')
        layer_overview = request.POST.get('selected_overview_layer')
        viewer_default_crs = request.POST.get('srs')
        viewer_preferred_ui = request.POST.get('viewer_preferred_ui', settings.DEFAULT_VIEWER_UI)
        overview_options = _overview_options_from_post(request)
        hidden_drawer_tabs = core_utils.hidden_drawer_tabs_from_post(request.POST)


        is_public = False
        if 'is_public' in request.POST:
            is_public = True
            
        show_project_icon = False
        if 'show_project_icon' in request.POST:
            show_project_icon = True

        restricted_extent = False
        if 'restricted_extent' in request.POST:
            restricted_extent = True

        has_image = False
        if 'project-image' in request.FILES:
            has_image = True
            
        has_logo = False
        if 'project-logo' in request.FILES:
            has_logo = True

        try:
            selected_base_layer = int(request.POST.get('selected_base_layer'))
        except:
            selected_base_layer = None
            
        # Número, como en project_update: get_json_toc lo compara con el id del grupo
        selected_base_group = None
        if 'selected_base_group' in request.POST:
            try:
                selected_base_group = int(request.POST.get('selected_base_group'))
            except (TypeError, ValueError):
                pass

        labels_added = None
        if 'labels_added' in request.POST:
            labels_added = request.POST.get('labels_added')

        if 'expiration_date_utc' in request.POST:
            expiration_date_utc = request.POST.get('expiration_date_utc')

        creator_user_role = auth_backend.get_primary_role(request.user.username)
        assigned_layergroups = []
        assigned_read_roles = []
        assigned_manage_roles = []
        selectable_group_ids = _posted_selectable_group_ids(request.POST)
        for key in request.POST:
            if 'layergroup-' in key:
                assigned_layergroups.append(int(key.split('-')[1]))
            if 'read-role-' in key:
                assigned_read_roles.append(key[len('read-role-'):])
            if 'manage-role-' in key:
                assigned_manage_roles.append(key[len('manage-role-'):])
        selectable_groups = any(
            alg in selectable_group_ids and not _layergroup_is_base(alg, selected_base_group)
            for alg in assigned_layergroups
        )

        if name == '':
            groups = core_utils.get_checked_project_roles(assigned_read_roles, assigned_manage_roles, creator_user_role)
            message = _('You must enter an project name')
            return render(request, 'project_add.html',
                          {
                            'message': message,
                            'layergroups': _get_prepared_layer_groups(request),
                            'tools': project_tools,
                            'groups': groups,
                            'has_geocoding_plugin': has_geocoding_plugin,
                            'form': form
                          }
                        )

        if _valid_projectname_regex.search(name) == None:
            groups = core_utils.get_checked_project_roles(assigned_read_roles, assigned_manage_roles, creator_user_role)
            message = _("Invalid project name: '{value}'. Identifiers must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers").format(value=name)
            return render(request, 'project_add.html',
                          {
                            'message': message,
                            'layergroups': _get_prepared_layer_groups(request),
                            'tools': project_tools,
                            'groups': groups,
                            'has_geocoding_plugin': has_geocoding_plugin,
                            'form': form
                          }
                        )
    
        toc_order = core_utils.get_json_toc(assigned_layergroups, selected_base_group, json.loads(layer_group_order))

        if Project.objects.filter(name=name).exists():
            groups = core_utils.get_checked_project_roles(assigned_read_roles, assigned_manage_roles, creator_user_role)
            message = _('Project name already exists')
            return render(request, 'project_add.html', {'message': message,
                                                        'tools': project_tools ,
                                                        'layergroups': _get_prepared_layer_groups(request),
                                                        'groups': groups,
                                                        'has_geocoding_plugin': has_geocoding_plugin,
                                                        'form': form
                                                    })

        if layer_overview == '':
            custom_overview = False
        else:
            custom_overview = True

        project = Project(
            name = name,
            title = title,
            logo_link = logo_link,
            description = description,
            center_lat = latitude,
            center_lon = longitude,
            zoom = int(float(zoom)),
            extent = extent,
            toc_order = toc_order,
            toc_mode = toc_mode,
            created_by = request.user.username,
            is_public = is_public,
            listed = core_utils.listed_from_post(request.POST, is_public),
            show_project_icon = show_project_icon,
            selectable_groups = selectable_groups,
            restricted_extent = restricted_extent,
            extent4326_minx = extent4326_minx,
            extent4326_miny = extent4326_miny,
            extent4326_maxx = extent4326_maxx,
            extent4326_maxy = extent4326_maxy,
            tools = tools,
            labels = labels_added,
            custom_overview = custom_overview,
            layer_overview = layer_overview,
            viewer_default_crs = viewer_default_crs,
            viewer_preferred_ui = viewer_preferred_ui,
            overview_options = overview_options,
            hidden_drawer_tabs = hidden_drawer_tabs
        )
        if expiration_date_utc is not None and expiration_date_utc != '':
            try:
                ts = int(expiration_date_utc) / 1000
                project.expiration_date = datetime.datetime.fromtimestamp(ts)
            except Exception as e:
                pass
        else:
            project.expiration_date = None

        project.save()
        
        if has_image:
            project.image = request.FILES['project-image']
            project.save()
        
        if has_logo:
            project.logo = request.FILES['project-logo']
            project.save()

        for alg in assigned_layergroups:
            layergroup = LayerGroup.objects.get(id=alg)
            baselayer_group = False
            if selected_base_group is not None and alg == selected_base_group:
                baselayer_group = True
            project_layergroup = ProjectLayerGroup(
                project = project,
                layer_group = layergroup,
                multiselect = True,
                baselayer_group = baselayer_group,
                selectable = (not baselayer_group) and alg in selectable_group_ids,
            )
            project_layergroup.save()
            if baselayer_group and selected_base_layer:
                project_layergroup.default_baselayer = selected_base_layer
                project_layergroup.save()

        ProjectRole.objects.filter(project_id=project.id).delete()
        roles = auth_backend.get_all_roles()
        admin_role = auth_backend.get_admin_role()
        mandatory_roles = [admin_role, creator_user_role]
        assigned_read_roles.extend(mandatory_roles)
        assigned_manage_roles.extend(mandatory_roles)
        for role in set(assigned_read_roles):
            if role in roles:
                project_role = ProjectRole(
                    project = project,
                    role = role,
                    permission = ProjectRole.PERM_READ
                )
                project_role.save()
        for role in set(assigned_manage_roles):
            if role in roles:
                project_role = ProjectRole(
                    project = project,
                    role = role,
                    permission = ProjectRole.PERM_MANAGE
                )
                project_role.save()

        _notify_project_form_saved(request, project, created=True)

        if 'redirect' in request.GET:
            redirect_var = request.GET.get('redirect')
            if redirect_var == 'new-layer-group':
                url = reverse('layergroup_add_with_project', kwargs={'project_id': project.id}) + '?redirect=project-update'
                return redirect(url)

        return redirect('project_list')

    else:
        creator_role = auth_backend.get_primary_role(request.user.username)
        roles = core_utils.get_all_roles_checked_by_project(None, creator_user_role=creator_role)
        prepared_layer_groups = _get_prepared_layer_groups(request)
        labels = []
        for l in settings.PRJ_LABELS:
            labels.append({'label': l, 'checked': ''})

        print(settings.DEFAULT_VIEWER_UI)

        return render(request,
            'project_add.html',
            {
                'layergroups': prepared_layer_groups,
                'tools': project_tools,
                'groups': roles,
                'has_geocoding_plugin': has_geocoding_plugin,
                'label_list': labels,
                'form': form,
                'REACT_SPA_UI': Project.REACT_SPA_UI if Project.REACT_SPA_UI in settings.VIEWER_UI_CHOICES else None,
                'BOOTSTRAP_UI': Project.BOOTSTRAP_UI if Project.BOOTSTRAP_UI in settings.VIEWER_UI_CHOICES else None,
                'DEFAULT_VIEWER_UI': settings.DEFAULT_VIEWER_UI if settings.DEFAULT_VIEWER_UI in settings.VIEWER_UI_CHOICES else settings.VIEWER_UI_CHOICES[0]
            }
        )


@login_required()
@staff_required
def project_update(request, pid):
    # La lista solo enseña «Modificar» a quien puede gestionar el proyecto; aquí se exige también,
    # para que no baste con escribir la URL (GET y POST)
    project_to_check = get_object_or_404(Project, id=int(pid))
    if not project_to_check.can_manage(request):
        return forbidden_view(request)

    has_geocoding_plugin = False
    if 'gvsigol_plugin_geocoding' in settings.INSTALLED_APPS:
        from gvsigol_plugin_geocoding.models import Provider
        providers = Provider.objects.all()
        has_geocoding_plugin = providers.__len__() > 0

    if request.method == 'POST':
        name = request.POST.get('project-name')
        title = request.POST.get('project-title')
        logo_link = request.POST.get('project-logo-link')
        description = request.POST.get('project-description')
        latitude = request.POST.get('center-lat')
        longitude = request.POST.get('center-lon')
        extent = core_utils.get_canonical_epsg3857_extent(request.POST.get('extent'))
        extent4326_minx = request.POST.get('extent4326_minx')
        extent4326_miny = request.POST.get('extent4326_miny')
        extent4326_maxx = request.POST.get('extent4326_maxx')
        extent4326_maxy = request.POST.get('extent4326_maxy')
        zoom = request.POST.get('zoom')
        layer_group_order = request.POST.get('toc_value')
        toc_mode = request.POST.get('toc_mode')
        tools = core_utils.normalize_project_tools_json(request.POST.get('project_tools'))
        expiration_date_utc = request.POST.get('expiration_date_utc')
        layer_overview = request.POST.get('selected_overview_layer')
        viewer_default_crs = request.POST.get('srs')
        viewer_preferred_ui = request.POST.get('viewer_preferred_ui', settings.FALLBACK_VIEWER_UI)
        overview_options = _overview_options_from_post(request)
        hidden_drawer_tabs = core_utils.hidden_drawer_tabs_from_post(request.POST)

        is_public = False
        if 'is_public' in request.POST:
            is_public = True
            
        show_project_icon = False
        if 'show_project_icon' in request.POST:
            show_project_icon = True

        restricted_extent = False
        if 'restricted_extent' in request.POST:
            restricted_extent = True

        try:
            selected_base_layer = int(request.POST.get('selected_base_layer'))
        except:
            selected_base_layer = None
            
        selected_base_group = None
        if 'selected_base_group' in request.POST:
            try:
                selected_base_group = int(request.POST.get('selected_base_group'))
            except:
                pass

        label_added = None
        if 'labels_added' in request.POST:
            labels_added = request.POST.get('labels_added')

        assigned_layergroups = []
        assigned_read_roles = []
        assigned_manage_roles = []
        selectable_group_ids = _posted_selectable_group_ids(request.POST)
        for key in request.POST:
            if 'layergroup-' in key:
                assigned_layergroups.append(int(key.split('-')[1]))
            if 'read-role-' in key:
                assigned_read_roles.append(key[len('read-role-'):])
            if 'manage-role-' in key:
                assigned_manage_roles.append(key[len('manage-role-'):])
        selectable_groups = any(
            alg in selectable_group_ids and not _layergroup_is_base(alg, selected_base_group)
            for alg in assigned_layergroups
        )

        has_image = False
        if 'project-image' in request.FILES:
            has_image = True
            
        has_logo = False
        if 'project-logo' in request.FILES:
            has_logo = True

        if layer_overview == '':
            custom_overview = False
        else:
            custom_overview = True

        project = Project.objects.get(id=int(pid))

        old_order = project.toc_order
        old_layer_groups = []
        for lg in ProjectLayerGroup.objects.filter(project_id=project.id):
            old_layer_groups.append(lg.layer_group.id)

        if not old_order or (old_order != layer_group_order) or list(assigned_layergroups) != list(old_layer_groups):
            project.toc_order = core_utils.get_json_toc(assigned_layergroups, selected_base_group, json.loads(layer_group_order))

        name = re.sub(r'[^a-zA-Z0-9_\- ]', r'', name)
        name = re.sub(' ','',name)

        project.name = name
        project.title = title
        project.logo_link = logo_link
        project.description = description
        project.center_lat = latitude
        project.center_lon = longitude
        project.zoom = int(float(zoom))
        project.extent = extent
        project.is_public = is_public
        project.listed = core_utils.listed_from_post(request.POST, is_public, project.listed)
        project.toc_mode = toc_mode
        project.tools = tools
        project.show_project_icon = show_project_icon
        project.selectable_groups = selectable_groups
        project.restricted_extent = restricted_extent
        project.extent4326_minx = extent4326_minx
        project.extent4326_miny = extent4326_miny
        project.extent4326_maxx = extent4326_maxx
        project.extent4326_maxy = extent4326_maxy
        project.labels = labels_added
        project.custom_overview = custom_overview
        project.layer_overview = layer_overview
        project.viewer_default_crs = viewer_default_crs
        project.viewer_preferred_ui = viewer_preferred_ui
        project.hidden_drawer_tabs = hidden_drawer_tabs
        if overview_options is not None:
            project.overview_options = overview_options

        if expiration_date_utc is not None and expiration_date_utc != '':
            try:
                ts = int(expiration_date_utc) / 1000
                #project.expiration_date = datetime.datetime.fromtimestamp(ts)
                aware_datetime = timezone.make_aware(datetime.datetime.fromtimestamp(ts), timezone=timezone.get_current_timezone())
                project.expiration_date=aware_datetime
            except Exception as e:
                pass
        else:
            project.expiration_date = None
        

        if has_image:
            project.image = request.FILES['project-image']
            
        if has_logo:
            project.logo = request.FILES['project-logo']

        project.save()

        for lg in ProjectLayerGroup.objects.filter(project_id=project.id):
            lg.delete()
            
        for alg in assigned_layergroups:
            layergroup = LayerGroup.objects.get(id=alg)
            baselayer_group = False
            try:
                if alg == selected_base_group:
                    baselayer_group = True
            except:
                print('ERROR: selected_base_group is not defined')
            project_layergroup = ProjectLayerGroup(
                project = project,
                layer_group = layergroup,
                multiselect = True,
                baselayer_group = baselayer_group,
                selectable = (not baselayer_group) and alg in selectable_group_ids,
            )
            project_layergroup.save()
            if baselayer_group and selected_base_layer:
                project_layergroup.default_baselayer = selected_base_layer
                project_layergroup.save()

        ProjectRole.objects.filter(project_id=project.id).delete()
        roles = auth_backend.get_all_roles()
        for role in assigned_read_roles:
            if role in roles:
                project_role = ProjectRole(
                    project = project,
                    role = role,
                    permission = ProjectRole.PERM_READ
                )
                project_role.save()
        for role in assigned_manage_roles:
            if role in roles:
                project_role = ProjectRole(
                    project = project,
                    role = role,
                    permission = ProjectRole.PERM_MANAGE
                )
                project_role.save()

        admin_role = auth_backend.get_admin_role()
        project_role = ProjectRole(
            project = project,
            role = admin_role,
            permission = ProjectRole.PERM_READ
        )
        project_role.save()
        project_role = ProjectRole(
            project = project,
            role = admin_role,
            permission = ProjectRole.PERM_MANAGE
        )
        project_role.save()

        _notify_project_form_saved(request, project, created=False)

        if 'redirect' in request.GET:
            redirect_var = request.GET.get('redirect')
            if redirect_var == 'new-layer-group':
                url = reverse('layergroup_add_with_project', kwargs={'project_id': project.id}) + '?redirect=project-update'
                return redirect(url)

        return redirect('project_list')

    else:
        project = Project.objects.get(id=int(pid))
        creator_role = auth_backend.get_primary_role(project.created_by)
        roles = core_utils.get_all_roles_checked_by_project(project, creator_user_role=creator_role)
        layer_groups = core_utils.get_all_layer_groups_checked_by_project(request, project)
        layer_groups.sort(key=_layer_group_sort_key)

        if project.toc_order:
            toc = json.loads(project.toc_order)
        else:
            toc = {}
        ordered_toc = {}
        for g in layer_groups:
            if g.get('checked'):
                if g.get('baselayer_group', False):
                    order = 500
                else:
                    order = 1000
                layers = {}
                for gnames in toc:
                    if g['name'] == gnames:
                        group = toc.get(gnames)
                        order = group.get('order', order)
                        ordered_layers = sorted(iter(group.get('layers').items()), key=lambda x_y: x_y[1]['order'], reverse=True)
                        layers = ordered_layers
                        break
                ordered_toc[g['name']] = {'name': g['name'], 'id': g['id'], 'title': g['title'], 'order': order, 'layers': layers}
        ordered_toc = sorted(iter(ordered_toc.items()), key=lambda x_y2: x_y2[1]['order'], reverse=True)
        if project.tools:
            try:
                projectTools = json.loads(project.tools)
                # get all tools to ensure the config includes all existing tools
                all_tools = get_available_tools(False, False)
                for tool in all_tools:
                    for projectTool in projectTools:
                        if projectTool['name'] == tool['name']:
                            tool['checked'] = projectTool['checked']
                            break
                projectTools = all_tools
            except:
                projectTools = get_available_tools(True, True)
        else:
            projectTools = get_available_tools(True, True)
        for lg in layer_groups:
            lg['layers'] = []
            layers = Layer.objects.filter(layer_group_id=lg['id']).order_by('-order', '-id')
            for l in layers:   
                baselayer = False           
                if lg['baselayer_group']:
                    if l.id == lg['default_baselayer']:
                        baselayer = True
                lg['layers'].append({
                    'id': l.id,
                    'title': l.title,
                    'baselayer': baselayer
                })
        
        labels_added = []
        if project.labels:
            labels_added = project.labels.split(',')   

        labels = []
        for l in settings.PRJ_LABELS:
            check = ''
            for la in labels_added:
                if l == la:
                    check = 'checked'
            labels.append({'label': l, 'checked': check})
        
        if project.expiration_date is not None:
            project.expiration_date = int(project.expiration_date.timestamp() * 1000)
        
        if not project.viewer_preferred_ui:
            project.viewer_preferred_ui = settings.FALLBACK_VIEWER_UI if settings.FALLBACK_VIEWER_UI in settings.VIEWER_UI_CHOICES else settings.VIEWER_UI_CHOICES[0]
        
        form = forms.getSupportedSRS()
        return render(request, 'project_update.html', {'tools': projectTools,
                                                       'pid': pid, 
                                                       'project': project,
                                                       'groups': roles,
                                                       'layergroups': layer_groups, 
                                                       'has_geocoding_plugin': has_geocoding_plugin, 
                                                       'toc': ordered_toc, 
                                                       'label_list': labels,
                                                       'hidden_drawer_tabs': core_utils.get_hidden_drawer_tabs(project),
                                                       'form': form,
                                                       'REACT_SPA_UI': Project.REACT_SPA_UI if Project.REACT_SPA_UI in settings.VIEWER_UI_CHOICES else None,
                                                       'BOOTSTRAP_UI': Project.BOOTSTRAP_UI if Project.BOOTSTRAP_UI in settings.VIEWER_UI_CHOICES else None
                                                       })


def _can_delete_project(user, project):
    """Eliminar un proyecto: solo superusuarios y quien lo creó (el permiso de gestión no basta)."""
    return user.is_superuser or (user.is_staff and project.created_by == user.username)


@login_required()
@staff_required
def project_delete(request, pid):
    if request.method == 'POST':
        project = Project.objects.filter(id=int(pid)).first()
        if project is None or not _can_delete_project(request.user, project):
            return HttpResponseForbidden(json.dumps({"deleted": False, "error": "Not allowed"}),
                                         content_type='application/json')
        try:
            project.delete()
            response = {
                'deleted': True
            }
            return HttpResponse(json.dumps(response, indent=4), content_type='project/json')
        except:
            logger.exception("Error deleting project")
            return HttpResponseForbidden({"deleted": False, "error": "Not allowed"})

def load(request, project_name):
    project = Project.objects.get(name__exact=project_name)

    if project.is_public:
        if request.user and request.user.is_authenticated:
            return redirect('load_project', project_name=project.name)
        else:
            return redirect('load_public_project', project_name=project.name)

    else:
        return redirect('load_project', project_name=project.name)

@login_required()
@cache_control(max_age=86400)
def load_project(request, project_name):
    if core_utils.can_read_project(request, project_name):
        project = Project.objects.get(name__exact=project_name)

        plugins_config = core_utils.get_plugins_config()
        enabled_plugins = core_utils.get_enabled_plugins(project)
        resp = {
            'has_image': bool(project.image),
            'supported_crs': core_utils.get_supported_crs(),
            'project': project,
            'project_logo': project.logo_url,
            'project_image': project.image_url,
            'pid': project.id,
            'extra_params': json.dumps(request.GET),
            'plugins_config': plugins_config,
            'enabled_plugins': enabled_plugins,
            'is_shared_view': False,
            'main_page': settings.LOGOUT_REDIRECT_URL,
            'is_viewer_template': True,
            'project_title' : project.title,
            'viewer_default_crs': project.viewer_default_crs
        }
        response = render(request, 'viewer.html', resp)

        #Expira la caché cada día
        tomorrow = datetime.datetime.now() + datetime.timedelta(days = 1)
        tomorrow = datetime.datetime.replace(tomorrow, hour=0, minute=0, second=0)
        expires = datetime.datetime.strftime(tomorrow, "%a, %d-%b-%Y %H:%M:%S GMT")
        response.set_cookie('key', expires = expires)

        record_event(actor_for(request.user, project), VERB_PROJECT, action_object=project, channel=CHANNEL_CLASSIC)

        return response

    else:
        return render(request, 'illegal_operation.html', {})


@cache_control(max_age=86400)
@public_api_throttle()
def load_public_project(request, project_name):
    project = Project.objects.get(name__exact=project_name)
    if not core_utils.can_read_project(request, project):
        return render(request, 'illegal_operation.html', {})

    plugins_config = core_utils.get_plugins_config()
    enabled_plugins = core_utils.get_enabled_plugins(project)
    response = render(request, 'viewer.html', {
        'has_image': bool(project.image),
        'supported_crs': core_utils.get_supported_crs(),
        'project': project,
        'project_logo': project.logo_url,
        'project_image': project.image_url,
        'pid': project.id,
        'extra_params': json.dumps(request.GET),
        'plugins_config': plugins_config,
        'enabled_plugins': enabled_plugins,
        'is_shared_view': False,
        'main_page': settings.LOGOUT_REDIRECT_URL,
        'is_viewer_template': True,
        'project_title' : project.title,
        'viewer_default_crs': project.viewer_default_crs
        }
    )

    #Expira la caché cada día
    tomorrow = datetime.datetime.now() + datetime.timedelta(days = 1)
    tomorrow = datetime.datetime.replace(tomorrow, hour=0, minute=0, second=0)
    expires = datetime.datetime.strftime(tomorrow, "%a, %d-%b-%Y %H:%M:%S GMT")
    response.set_cookie('key', expires = expires)

    record_event(project, VERB_PROJECT, action_object=project, channel=CHANNEL_CLASSIC)

    return response


@login_required()
@xframe_options_exempt
@cache_control(max_age=86400)
def portable_project_load(request, project_name):
    if core_utils.can_read_project(request, project_name):
        project = Project.objects.get(name__exact=project_name)
        response = render(request, 'portable_viewer.html', {'supported_crs': core_utils.get_supported_crs(), 'project': project, 'pid': project.id, 'extra_params': json.dumps(request.GET)})
        #Expira la caché cada día
        tomorrow = datetime.datetime.now() + datetime.timedelta(days = 1)
        tomorrow = datetime.datetime.replace(tomorrow, hour=0, minute=0, second=0)
        expires = datetime.datetime.strftime(tomorrow, "%a, %d-%b-%Y %H:%M:%S GMT")
        response.set_cookie('key', expires = expires)
        return response
    else:
        return render(request, 'illegal_operation.html', {})


@login_required()
def blank_page(request):
    return render(request, 'blank_page.html', {})


def get_layer_styles(layer):
    styles = []
    # Por orden de creación, como en la administración
    stllyrs = list(StyleLayer.objects.filter(layer_id = layer.id).select_related('style').order_by('style_id'))
    # Escalas de las reglas de todos los estilos de la capa en una sola consulta: el visor no pide
    # teselas fuera del rango en que el estilo dibuja algo (gvsigol_symbology/scale_range.py)
    rule_scales = {}
    for style_id, minscale, maxscale in SymbologyRule.objects.filter(
            style_id__in=[s.style_id for s in stllyrs]).values_list('style_id', 'minscale', 'maxscale'):
        rule_scales.setdefault(style_id, []).append((minscale, maxscale))
    for stllyr in stllyrs:
        stl=stllyr.style
        if not stl.name.endswith('__tmp'):
            custom_legend_http_url = None
            if stl.has_custom_legend and stl.custom_legend_url:
                if stl.custom_legend_url.startswith('http://') or stl.custom_legend_url.startswith('https://'):
                    custom_legend_http_url = stl.custom_legend_url
                else:
                    custom_legend_http_url = settings.BASE_URL.rstrip('/') + '/' + stl.custom_legend_url.lstrip('/')
            style={
                'name' : stl.name,
                'title' : stl.title,
                'is_default': stl.is_default,
                'type': stl.type,
                'has_custom_legend': stl.has_custom_legend,
                'custom_legend_url': stl.custom_legend_url,
                'custom_legend_http_url': custom_legend_http_url,
                'scale_range': style_scale_range(stl.type, rule_scales.get(stl.id, [])),
                }
            styles.append(style)
    return styles

def get_default_style(layer):
    default = None
    stllyrs = StyleLayer.objects.filter(layer_id = layer.id)
    for stllyr in stllyrs:
        stl=stllyr.style
        if stl.is_default:
            default = stl
    return default
       

@csrf_exempt
@require_http_methods(['GET', 'POST', 'HEAD'])
@public_api_throttle()
def project_get_conf(request):
    errors = []
    if request.method == 'POST':
        pid = request.POST.get('pid')
        is_shared_view = json.loads(request.POST.get('shared_view'))
    elif request.method == 'GET':
        pid = request.GET.get('pid')
        is_shared_view = json.loads(request.GET.get('shared_view'))
    else:
        return HttpResponse('', content_type='application/json')

    project = Project.objects.get(id=int(pid))
    if not project.toc_order:
        project.toc_order = "{}"
    toc = json.loads(project.toc_order)
    user_roles = auth_backend.get_roles(request)

    used_crs = []
    crs_code = int('EPSG:4326'.split(':')[1])
    if crs_code in core_utils.get_supported_crs():
        epsg = core_utils.get_supported_crs()[crs_code]
        used_crs.append(epsg)
    crs_code = int('EPSG:3857'.split(':')[1])
    if crs_code in core_utils.get_supported_crs():
        epsg = core_utils.get_supported_crs()[crs_code]
        used_crs.append(epsg)
    crs_code = int('EPSG:4258'.split(':')[1])
    if crs_code in core_utils.get_supported_crs():
        epsg = core_utils.get_supported_crs()[crs_code]
        used_crs.append(epsg)

    project_layers_groups = ProjectLayerGroup.objects.filter(project_id=project.id).select_related("layer_group")
    layer_groups = []
    workspaces = []
    
    language = core_utils.get_iso_language(request)

    count = 0
    all_public = True
    for project_group in project_layers_groups:
        group = project_group.layer_group
        server = Server.objects.get(id=group.server_id)

        conf_group = {}
        conf_group['groupTitle'] = group.title
        conf_group['groupId'] = ''.join(random.choice(string.ascii_uppercase) for i in range(6))
        if toc.get(group.name):
            conf_group['groupOrder'] = toc.get(group.name).get('order')
        else:
            conf_group['groupOrder'] = count
        count = count + 1
        conf_group['groupName'] = group.name
        conf_group['cached'] = group.cached
        conf_group['visible'] = group.visible
        if project_group.baselayer_group:
            conf_group['visible'] = False 
        conf_group['basegroup'] = project_group.baselayer_group
        conf_group['selectable'] = bool(project_group.selectable) and not project_group.baselayer_group
        conf_group['wms_endpoint'] = server.getWmsEndpoint(relative=True)
        conf_group['wfs_endpoint'] = server.getWfsEndpoint(relative=True)
        conf_group['cache_endpoint'] = server.getCacheEndpoint(relative=True)
        layers_in_group = Layer.objects.filter(layer_group_id=group.id).order_by('order')
        layers = []
        
        allows_getmap = True
        servers_list = []
        
        idx = 0
        for l in layers_in_group:
            if not l.public:
                all_public = False
            if not l.external:
                try:
                    read_roles = services_utils.get_read_roles(l)
                    write_roles = services_utils.get_write_roles(l)
                    if request.user.is_superuser or l.public:
                        readable = True
                    else:
                        readable = False
                        for user_role in user_roles:
                            if user_role in read_roles:
                                readable = True
                                break
                    if readable:
                        layer = {}
                        layer['external'] = False
                        if project_group.baselayer_group:
                            layer['baselayer'] = True
                            if l.id == project_group.default_baselayer:
                                layer['default_baselayer'] = True
                            else:
                                layer['default_baselayer'] = False
                        else:
                            layer['baselayer'] = False
                            
                        layer['layer_id'] = l.id
                        layer['name'] = l.name
                        layer['title'] = l.title
                        layer['abstract'] = l.abstract
                        layer['visible'] = l.visible
                        layer['type'] = l.type
                        layer['queryable'] = l.queryable
                        layer['allow_download'] = l.allow_download
                        layer['allow_calculated_fields'] = l.allow_calculated_fields
                        # Información detallada: solo si tiene contenido real, con el HTML limpio
                        detailed_info = detailed_info_utils.viewer_payload(l)
                        layer['detailed_info_enabled'] = detailed_info['enabled']
                        layer['detailed_info_button_title'] = l.detailed_info_button_title
                        layer['detailed_info_html'] = detailed_info['html']
                        layer['real_time'] = l.real_time
                        layer['update_interval'] = l.update_interval
                        layer['time_enabled'] = l.time_enabled
                        if layer['time_enabled']:
                            layer['ref'] = l.id
                            layer['time_enabled_field'] = l.time_enabled_field
                            layer['time_enabled_endfield'] = l.time_enabled_endfield
                            layer['time_presentation'] = l.time_presentation
                            layer['time_resolution_year'] = l.time_resolution_year
                            layer['time_resolution_month'] = l.time_resolution_month
                            layer['time_resolution_week'] = l.time_resolution_week
                            layer['time_resolution_day'] = l.time_resolution_day
                            layer['time_resolution_hour'] = l.time_resolution_hour
                            layer['time_resolution_minute'] = l.time_resolution_minute
                            layer['time_resolution_second'] = l.time_resolution_second
                            layer['time_default_value_mode'] = l.time_default_value_mode
                            layer['time_default_value'] = l.time_default_value

                            layer['time_resolution'] = l.time_resolution

                        layer['cached'] = l.cached

                        order = int(conf_group['groupOrder']) + l.order
                        layer['order'] = order
                        layer['single_image'] = l.single_image
                        layer['read_roles'] = read_roles
                        layer['write_roles'] = write_roles
                        layer['public'] = l.public
                        layer['styles'] = get_layer_styles(l)

                        # Always reset: previous loop iteration must not leak params
                        # into a cached layer without external_params (NameError / wrong wmts_options).
                        params = {}
                        if l.external_params:
                            params = json.loads(l.external_params)
                            layer['format'] = params.get('format')
                        # Absent flag means a spatial layer. Non-spatial imports store false.
                        layer['has_geometry'] = params.get('has_geometry', True)

                        try:
                            json_conf = ast.literal_eval(l.conf)
                            layer['conf'] = json.dumps(json_conf)
                        except:
                            layer['conf'] = "{\"fields\":[]}"
                            pass

                        datastore = Datastore.objects.get(id=l.datastore_id)
                        workspace = Workspace.objects.get(id=datastore.workspace_id)
                        
                        servers_list.append(workspace.server.name)
                        
                        if datastore.type == 'v_SHP' or datastore.type == 'v_PostGIS':
                            layer['is_vector'] = True
                        else:
                            layer['is_vector'] = False

                        layer['is_view'] = False
                        if l.type == 'v_PostGIS':
                            src_key = l.source_name if l.source_name else l.name
                            try:
                                dbi, src, schema = l.get_db_connection()
                                with dbi as c:
                                    layer['is_view'] = (
                                        c.is_view(schema, src)
                                        or c.is_materialized_view(schema, src)
                                    )
                                    # Admin/ETL publish does not store has_geometry.
                                    # A PostGIS table with no geometry column is alphanumeric.
                                    if 'has_geometry' not in params:
                                        geom_cols = c.get_geometry_columns(src, schema) or []
                                        layer['has_geometry'] = len(geom_cols) > 0
                            except Exception:
                                logger.exception('Error checking is_view for layer %s', l.id)
                                layer['is_view'] = False
                            if not layer['is_view']:
                                try:
                                    layer['is_view'] = SqlView.objects.filter(
                                        datastore_id=l.datastore_id, name=src_key
                                    ).exists()
                                except Exception:
                                    logger.exception(
                                        'Error checking SqlView for layer %s', l.id
                                    )

                        defaultCrs = None
                        if str(datastore.type) == 'e_WMS':
                            defaultCrs = 'EPSG:4326'
                        else:
                            defaultCrs = l.native_srs

                        crs_code = int(defaultCrs.split(':')[1])
                        if crs_code in core_utils.get_supported_crs():
                            epsg = core_utils.get_supported_crs()[crs_code]
                            layer['crs'] = {
                                'crs': defaultCrs,
                                'units': epsg['units']
                            }
                            used_crs.append(epsg)
                            
                        layer['native_srs'] = l.native_srs
                        layer['native_extent'] = l.native_extent
                        layer['latlong_extent'] = l.latlong_extent
                        layer['opacity'] = 1
                        layer['wms_url'] = core_utils.get_wms_url(workspace)
                        layer['wms_url_no_auth'] = core_utils.get_wms_url(workspace)
                        if datastore.type.startswith('v_'):
                            layer['wfs_url'] = core_utils.get_wfs_url(workspace)
                            layer['wfs_url_no_auth'] = core_utils.get_wfs_url(workspace)
                        elif datastore.type.startswith('c_'):
                            layer['wcs_url'] = core_utils.get_wcs_url(workspace)
                        layer['namespace'] = core_utils.get_absolute_url(workspace.uri, request.META)
                        layer['workspace'] = workspace.name
                        layer['metadata'] = core_utils.get_layer_metadata_uuid(l)
                        layer['metadata_url'] = core_utils.get_catalog_url_from_uuid(request, layer['metadata'], lang=language.part2b)
                        if l.cached:
                            layer['cache_url'] = core_utils.get_cache_url(workspace)
                            if params.get('wmts_options'):
                                layer['wmts_options'] = services_utils.wmts_options_for_openlayers(params.get('wmts_options'), layer.get('format'), layer_styles=layer['styles'], projection=project.viewer_default_crs)
                        else:
                            layer['cache_url'] = core_utils.get_wms_url(workspace)

                        if datastore.type == 'e_WMS':
                            layer['legend'] = ""

                            if l.cached:
                                external_styles = params.get('styles') or []
                                if external_styles:
                                    normalized_styles = []
                                    default_style = None

                                    for style in external_styles:
                                        style_def = {
                                            'name': style.get('name'),
                                            'title': style.get('title') or style.get('name'),
                                            'is_default': style.get('is_default', False),
                                            'has_custom_legend': bool(style.get('custom_legend_url') or style.get('legend')),
                                            'custom_legend_url': style.get('custom_legend_url') or style.get('legend') or ''
                                        }
                                        normalized_styles.append(style_def)

                                        if style_def['is_default']:
                                            default_style = style_def

                                    if default_style is None and normalized_styles:
                                        default_style = normalized_styles[0]
                                        default_style['is_default'] = True

                                    layer['styles'] = normalized_styles

                                    if default_style and default_style.get('custom_legend_url'):
                                        legend_url = default_style['custom_legend_url']
                                        layer['legend'] = legend_url
                                        layer['legend_no_auth'] = legend_url
                                        layer['legend_graphic'] = legend_url
                                        layer['legend_graphic_no_auth'] = legend_url
                                        layer['legend_url'] = legend_url
                        else:
                            ls = get_default_style(l)
                            if ls is None:
                                layer['legend'] = core_utils.get_wms_url(workspace) + '?SERVICE=WMS&VERSION=1.1.1&layer=' + l.name + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on'
                                layer['legend_no_auth'] = core_utils.get_wms_url(workspace) + '?SERVICE=WMS&VERSION=1.1.1&layer=' + l.name + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on'
                                layer['legend_graphic'] = core_utils.get_wms_url(workspace) + '?SERVICE=WMS&VERSION=1.1.1&layer=' + l.name + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on'
                                layer['legend_graphic_no_auth'] = core_utils.get_wms_url(workspace) + '?SERVICE=WMS&VERSION=1.1.1&layer=' + l.name + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on'

                            else:
                                if not ls.has_custom_legend:
                                    layer['legend'] = core_utils.get_wms_url(workspace) + '?SERVICE=WMS&VERSION=1.1.1&layer=' + l.name + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on'
                                    layer['legend_no_auth'] = core_utils.get_wms_url(workspace) + '?SERVICE=WMS&VERSION=1.1.1&layer=' + l.name + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on'
                                    layer['legend_graphic'] = core_utils.get_wms_url(workspace) + '?SERVICE=WMS&VERSION=1.1.1&layer=' + l.name + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on'
                                    layer['legend_graphic_no_auth'] = core_utils.get_wms_url(workspace) + '?SERVICE=WMS&VERSION=1.1.1&layer=' + l.name + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on'
                                else:
                                    layer['legend'] = ls.custom_legend_url
                                    layer['legend_no_auth'] = ls.custom_legend_url
                                    layer['legend_graphic'] = core_utils.get_wms_url(workspace) + '?SERVICE=WMS&VERSION=1.1.1&layer=' + l.name + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on'
                                    layer['legend_graphic_no_auth'] = core_utils.get_wms_url(workspace) + '?SERVICE=WMS&VERSION=1.1.1&layer=' + l.name + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on'
                        
                        layer['timeout'] = l.timeout
                        _, urlicon = utils.get_layer_img(l.id, None)
                        layer['icon'] = urlicon 
                        layers.append(layer)

                        w = {}
                        w['name'] = workspace.name
                        w['wms_url'] = core_utils.get_wms_url(workspace)
                        workspaces.append(w)
                    idx = idx + 1

                except Exception as e:
                    logger.exception('error getting layer conf')
                    datastore = Datastore.objects.get(id=l.datastore_id)
                    workspace = Workspace.objects.get(id=datastore.workspace_id)

                    error = {
                        'layer': l.name,
                        'datastore': datastore.name,
                        'workspace': workspace.name,
                        'error': str(e)
                    }
                    errors.append(error)
                    pass
                
            else:
                allows_getmap = False
                
                layer = {}
                if project_group.baselayer_group:
                    layer['baselayer'] = True
                    if l.id == project_group.default_baselayer:
                        layer['default_baselayer'] = True
                    else:
                        layer['default_baselayer'] = False
                else:
                    layer['baselayer'] = False
                
                layer['layer_id'] = l.id
                layer['id'] = l.id
                layer['opacity'] = 1
                layer['external'] = True   
                layer['name'] = l.name
                layer['title'] = l.title
                layer['abstract'] = l.abstract
                layer['visible'] = l.visible
                layer['queryable'] = l.queryable
                layer['cached'] = l.cached
                layer['type'] = l.type
                # Información detallada: solo si tiene contenido real, con el HTML limpio
                detailed_info = detailed_info_utils.viewer_payload(l)
                layer['detailed_info_enabled'] = detailed_info['enabled']
                layer['detailed_info_button_title'] = l.detailed_info_button_title
                layer['detailed_info_html'] = detailed_info['html']
                layer['metadata'] = core_utils.get_layer_metadata_uuid(l)
                layer['metadata_url'] = core_utils.get_catalog_url_from_uuid(request, layer['metadata'], lang=language.part2b)

                if l.external_params:
                    params = json.loads(l.external_params)
                    if l.type == 'WMTS':
                        if 'wmts_options' in params:
                            wmts_options = params['wmts_options']
                            params['wmts_options'] = services_utils.wmts_options_for_openlayers(wmts_options, params['format'], projection=project.viewer_default_crs)
                            if 'capabilities' in params and 'tileGrid' in params['wmts_options']:
                                del params['capabilities']
                                
                        elif not 'capabilities' in params:
                            version = settings.WMTS_MAX_VERSION
                            if 'version' in params:
                                version = params['version']
                            wmts = WebMapTileService(params['url'], version=version)
                            capabilities = wmts.getServiceXML()
                            params['capabilities'] = capabilities.decode('utf-8')
                            l.external_params = json.dumps(params)
                            l.save()
                    elif l.type == 'WMS' and l.cached and params.get('wmts_options'):
                        try:
                            wmts_options = params['wmts_options']
                            params['wmts_options'] = services_utils.wmts_options_for_openlayers(
                                wmts_options, params.get('format'), projection=project.viewer_default_crs,
                                gwc_cached=True,
                            )
                        except Exception:
                            logger.exception(
                                "wmts_options_for_openlayers failed for external cached WMS layer id=%s; sending stored wmts_options as-is",
                                l.id,
                            )
                    if l.type == 'WMS':
                        params['styles'] = services_utils.mark_default_external_wms_style(
                            params.get('styles') or [], params.get('layers')
                        )
                    # Capas del catálogo de mapas base: nombre, atribución y miniatura. Después de
                    # cualquier guardado de params, para que estos datos no lleguen a la BD.
                    params = basemap_catalog.enrich_external_params(params)
                    layer.update(params)
                    if params.get('get_map_url'):
                        layer['url'] = params.get('get_map_url')
                    layer['external_url'] = params.get('get_map_url') or params.get('url', '')
                    layer['external_layers'] = params.get('layers', '')
                    layer['external_params'] = dict(params)
                    if l.type == 'WMS':
                        layer['styles'] = params.get('styles') or []

                order = int(conf_group['groupOrder']) + l.order
                layer['order'] = order
                
                layer['timeout'] = l.timeout
                if 'gvsigol_plugin_indices_teledeteccion' in settings.INSTALLED_APPS:
                    from gvsigol_plugin_indices_teledeteccion import service as indices_teledeteccion_service
                    indices_teledeteccion_service.adjust_viewer_layer_dict(layer)
                layers.append(layer)
        
        if allows_getmap:
            if len(servers_list) > 0 :
                allows_getmap = all(elem == servers_list[0] for elem in servers_list)        
        conf_group['allows_getmap'] = allows_getmap
        
        if len(layers) > 0:
            ordered_layers = sorted(layers, key=itemgetter('order'), reverse=True)
            conf_group['layers'] = ordered_layers
            layer_groups.append(conf_group)

    supported_crs = core_utils.get_supported_crs(used_crs)
    ordered_layer_groups = sorted(layer_groups, key=itemgetter('groupOrder'), reverse=True)

    resource_manager = 'gvsigol'
    if 'gvsigol_plugin_alfresco' in gvsigol.settings.INSTALLED_APPS:
        resource_manager = 'alfresco'



    auth_urls = []
    for s in Server.objects.all():
        auth_url = s.frontend_url 
        if auth_url.startswith(settings.BASE_URL):
            auth_url = auth_url.replace(settings.BASE_URL, '')
        auth_urls.append(auth_url)
    project_tools = json.loads(project.tools) if project.tools else get_available_tools(True, True)
    project_tools = core_utils.normalize_project_tools(project_tools)

    gvsigol_app = None
    for app in settings.INSTALLED_APPS:
        if 'gvsigol_app_' in app:
            gvsigol_app = app

    conf = {
        'pid': pid,
        'gvsigol_app': gvsigol_app,
        'project_name': project.name,
        'project_title': project.title,
        'project_logo': project.logo_url,
        'project_logo_link': project.logo_link,
        'project_image': project.image_url,
        'project_tools': project_tools,
        "view": {
            "restricted_extent": project.restricted_extent,
            "extent": [ float(f) for f in project.extent.split(',') ] if project.extent else None,
            "extent4326": [project.extent4326_minx, project.extent4326_miny, project.extent4326_maxx, project.extent4326_maxy],
            "center_lat": project.center_lat,
            "center_lon": project.center_lon,
            "zoom": project.zoom,
            "max_zoom_level": gvsigol.settings.MAX_ZOOM_LEVEL
        },
        'supported_crs': supported_crs,
        'workspaces': workspaces,
        'layerGroups': ordered_layer_groups,
        'tools': gvsigol.settings.GVSIGOL_TOOLS,
        'tile_size': gvsigol.settings.TILE_SIZE,
        'is_public_project': project.is_public,
        'show_project_icon': project.show_project_icon,
        'selectable_groups': any(g.get('selectable') for g in ordered_layer_groups),
        'resource_manager': resource_manager,
        'remote_auth': settings.AUTH_WITH_REMOTE_USER,
        'temporal_advanced_parameters': gvsigol.settings.TEMPORAL_ADVANCED_PARAMETERS,
        'errors': errors,
        'auth_urls': auth_urls,
        'check_tileload_error': settings.CHECK_TILELOAD_ERROR,
        'SHP_DOWNLOAD_DEFAULT_ENCODING': getattr(settings, 'SHP_DOWNLOAD_DEFAULT_ENCODING', 'UTF-8'),
        'custom_overview': project.custom_overview,
        'layer_overview': project.layer_overview,
        'overview_options': project.get_overview_options(),
        'viewer_default_crs': project.viewer_default_crs      
        
    }
    
    if language:
        conf['language'] = {
            'iso639_1': request.LANGUAGE_CODE,
            'iso639_2b': language.part2b
        }
    

    if request.user and request.user.id:
        conf['user'] = {
            'id': request.user.id,
            'username': request.user.first_name + ' ' + request.user.last_name,
            'login': request.user.username,
            'email': request.user.email,
            'permissions': {
                'is_superuser': is_superuser(request.user),
                'roles': auth_backend.get_roles(request)
            }
        }
        if request.session.get('oidc_access_token'):
            conf['user']['token'] = request.session.get('oidc_access_token')
            conf['user']['refresh_token'] = request.session.get('oidc_refresh_token')
            try:
                conf['user']['refresh_url'] = django_settings.OIDC_OP_TOKEN_ENDPOINT
                conf['user']['client_id'] = django_settings.OIDC_RP_CLIENT_ID
            except:
                pass
        else:
            try:
                conf['user']['credentials'] = {
                    'username': request.session['username'],
                    'password': request.session['password']
                }
            except KeyError:
                # happens when using OIDC auth, the session has expired and the token has not been provided
                logger.debug(str(user_roles))
                return JsonResponse({"status": "error", "message": "Token missing or expired"}, status=401)
    if is_shared_view:
        view_name = request.GET.get('shared_view_name')
        shared_view = SharedView.objects.get(name__exact=view_name)
        state = json.loads(shared_view.state)

        conf = core_utils.set_state(conf, state)

    indent = 4 if settings.DEBUG else None
    response = HttpResponse(json.dumps(conf, indent=indent), content_type='application/json')
    all_public = all_public and project.is_public
    if all_public and ((not request.user) or (not request.user.is_authenticated)):
        setattr(response, GVSIGOL_SET_STATIC_CACHE_RESPONSE_KEY, True)
    return response


@login_required()
@staff_required
def toc_update(request, pid):
    if request.method == 'POST':
        project = Project.objects.get(id=int(pid))
        toc = request.POST.get('toc')
        project.toc_order = toc
        project.save()

        # The order of the groups only lives in toc_order: GeoServer layer groups
        # do not depend on it, so there is nothing to publish here
        return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')

    else:
        project = Project.objects.get(id=int(pid))
        toc = json.loads(project.toc_order)
        for g in toc:
            group = toc.get(g)
            ordered_layers = sorted(iter(group.get('layers').items()), key=lambda x_y3: x_y3[1]['order'], reverse=True)
            group['layers'] = ordered_layers
        ordered_toc = sorted(iter(toc.items()), key=lambda x_y4: x_y4[1]['order'], reverse=True)
        return render(request, 'toc_update.html', {'toc': ordered_toc, 'pid': pid, 'project': project})

@public_api_throttle()
def export(request, pid):
    p = Project.objects.get(id=pid)
    image = p.image_url
    return render(request, 'app_print_template.html', {'print_logo_url': unquote(image)})

def ogc_services(request):
    groups = []
    for service_type, label in (('WMS', _('WMS Services')), ('WMTS', _('WMTS Services')), ('WFS', _('WFS Services')), ('CSW', _('CSW Services'))):
        services = list(ServiceUrl.objects.filter(type=service_type))
        if services:
            groups.append({'type': service_type, 'label': label, 'services': services})
    return render(request, 'services_view.html', {'groups': groups})

@public_api_throttle()
def public_layers(request):
    rows = core_utils.get_public_layer_catalog()
    return render(request, 'public_layers.html', {'layers': rows})

def select_public_project(request):
    # Same source and order as the public viewers section of the landing page:
    # public projects and applications merged, following the global home order.
    items = core_utils.get_public_items_ordered()

    if len(items) == 1:
        return redirect(items[0]['url'])

    public_items = []
    projects = []
    apps = []
    for item in items:
        entry = dict(item)
        entry['image'] = unquote(entry.get('image') or '')
        entry['absurl'] = entry['url']
        public_items.append(entry)
        if entry['item_type'] == 'app':
            apps.append(entry)
        else:
            projects.append(entry)
    return render(request, 'select_public_project.html', {
        'items': public_items,
        'projects': projects,
        'applications': apps,
    })

@public_api_throttle()
def select_public_mobile_project(request):
    # Same source and order as the desktop public viewers page, but project
    # links point to the mobile viewer.
    items = core_utils.get_public_items_ordered(mobile=True)

    if len(items) == 1:
        return redirect(items[0]['url'])

    public_items = []
    projects = []
    apps = []
    for item in items:
        entry = dict(item)
        entry['image'] = unquote(entry.get('image') or '')
        entry['absurl'] = entry['url']
        public_items.append(entry)
        if entry['item_type'] == 'app':
            apps.append(entry)
        else:
            projects.append(entry)
    return render(request, 'select_public_mobile_project.html', {
        'items': public_items,
        'projects': projects,
        'applications': apps,
    })

def get_manual(request, doc_name, forced_lang=None, default=None):
    if forced_lang:
        lang = forced_lang
    else:
        lang = request.LANGUAGE_CODE

    base_docs_url = getattr(settings, 'DOCS_PATH', os.path.join(settings.STATIC_ROOT, '../../docs'))

    doc_path = os.path.join(base_docs_url, lang, doc_name)
    if os.path.exists(doc_path):
        return {
            'url': settings.DOCS_URL + os.path.relpath(doc_path, base_docs_url),
            'lang': forced_lang
        }
    elif not forced_lang:
        # Idioma de respaldo: el principal del entorno y, por último, el de origen (es)
        for code in docs_center.lang_codes(lang)[1:]:
            found = get_manual(request, doc_name, code)
            if found:
                return found
    return default


def _docs_lang_codes(lang):
    return docs_center.lang_codes(lang)


def _first_pdf_in_docs(docs_root, lang):
    """PDF en docs/<idioma>/; si no hay, el de es. Devuelve (ruta, idioma_marcado)."""
    for code in _docs_lang_codes(lang):
        folder = os.path.join(docs_root, code)
        if not os.path.isdir(folder):
            continue
        try:
            names = sorted(
                name for name in os.listdir(folder) if name.lower().endswith('.pdf'))
        except OSError:
            continue
        if names:
            return os.path.join(folder, names[0]), (None if code == lang else code)
    return None, None


def _find_plugin_manual(app_name, lang, plugins_base_path, base_docs_url):
    lang_path = os.path.join(plugins_base_path, app_name, app_name + '_' + lang + '.pdf')
    if os.path.exists(lang_path):
        return lang_path, None
    es_path = os.path.join(plugins_base_path, app_name, app_name + '_es.pdf')
    if os.path.exists(es_path):
        return es_path, 'es'
    try:
        import importlib
        module = importlib.import_module(app_name)
        plugin_root = os.path.dirname(module.__file__)
        manual_dir = os.path.join(plugin_root, 'resources', 'manual')
        for candidate in (
            os.path.join(manual_dir, 'manual_emergencias.pdf'),
            os.path.join(manual_dir, app_name + '_' + lang + '.pdf'),
            os.path.join(manual_dir, app_name + '_es.pdf'),
        ):
            if os.path.isfile(candidate):
                return candidate, None
        # Algunos plugins dejan el PDF en docs/<idioma>/ junto al paquete.
        docs_root = os.path.normpath(os.path.join(plugin_root, '..', 'docs'))
        docs_pdf, docs_lang = _first_pdf_in_docs(docs_root, lang)
        if docs_pdf:
            return docs_pdf, docs_lang
    except Exception:
        pass
    return None, None


def _whats_new_url(request):
    """Página «Novedades» para la portada de documentación (con sesión y la función activa)."""
    from gvsigol_core import whats_new
    if request.user.is_authenticated and whats_new.enabled() and whats_new.installed_release():
        return reverse('whats_new_history')
    return None


@public_api_throttle()
def documentation(request):
    lang = request.LANGUAGE_CODE
    base_docs_url = getattr(settings, 'DOCS_PATH', os.path.join(settings.STATIC_ROOT, '../../docs'))

    # Visor y móvil: cualquiera, también sin sesión. La guía de administración, solo quien
    # administra. El PDF no se pone en el contexto si este usuario no debe verlo.
    admin = get_manual(request, 'gvsigol_admin_guide.pdf') if docs_center.can_read_admin_manuals(request.user) else None
    mobile = get_manual(request, 'gvsigmapps_manual.pdf')
    
    # Obtener viewers disponibles, por defecto ambos si no está definido
    
    
    available_viewers = getattr(settings, 'VIEWER_UI_CHOICES', [Project.REACT_SPA_UI, Project.BOOTSTRAP_UI])
    
    if isinstance(available_viewers, str):
        import ast
        try:
            available_viewers = ast.literal_eval(available_viewers)
        except Exception as e:
            available_viewers = ['react_spa_ui', 'bootstrap_ui']
    elif isinstance(available_viewers, list) and len(available_viewers) == 1 and isinstance(available_viewers[0], str):
        import ast
        try:
            available_viewers = ast.literal_eval(available_viewers[0])
        except Exception as e:
            available_viewers = ['react_spa_ui', 'bootstrap_ui']
    
    
    # Solo cargar los manuales de viewers que están en VIEWER_UI_CHOICES
    viewer = get_manual(request, 'gvsigol_user_manual.pdf') if 'bootstrap_ui' in available_viewers else None
    spaviewer = get_manual(request, 'gvsigolfrontend_manual.pdf') if 'react_spa_ui' in available_viewers else None
    

    
    
    plugins_base_path = base_docs_url + '/plugins'
    plugin_manuals = []
    # El mismo catálogo en el escritorio, en un plugin, en el visor clásico, en el SPA y en un panel.
    apps_to_scan = docs_center.extension_manuals_to_scan(request.user, settings.INSTALLED_APPS)

    # Los plugins con manual en Markdown visible ya no buscan su PDF. Si el Markdown existe pero
    # este usuario no puede verlo, se mantiene el PDF.
    visible_md = docs_center.visible_manuals(request.user)
    md_apps_visible = {manual.app for manual in visible_md}
    for app_name in apps_to_scan:
        if app_name in md_apps_visible:
            continue
        the_path, manual_lang = _find_plugin_manual(
            app_name, lang, plugins_base_path, base_docs_url
        )
        if not the_path:
            continue
        if the_path.startswith(base_docs_url):
            the_url = settings.DOCS_URL + os.path.relpath(the_path, base_docs_url)
        elif app_name == 'gvsigol_plugin_libraemergencias':
            the_url = request.build_absolute_uri(reverse('servir_manual_emergencias'))
        elif app_name == 'gvsigol_plugin_panels':
            the_url = request.build_absolute_uri(reverse('panels_manual'))
        else:
            continue
        plugin_manuals.append({
            'url': the_url,
            'title': _(app_name + ' manual title'),
            'desc': _(app_name + ' manual desc'),
            'lang': manual_lang
        })
        
    # Manuales en Markdown: el core según su público (visores o administración) y el resto con
    # los plugins. El mismo reparto se usa en el índice y en el lateral del lector.
    md_cards = {'viewer': [], 'admin': [], 'plugins': [], 'mobile': []}
    admin_core = docs_center.STAFF_CORE_APPS | docs_center.SUPERUSER_CORE_APPS

    # Tarjetas PDF del entorno (docs.yml de su app). Un override ocupa el sitio del manual que sustituye.
    env_cards = docs_center.visible_cards(request.user)
    overrides = {card.replaces: card for card in env_cards if card.replaces}

    def pdf_card(card):
        _path, used_lang = card.file_for(lang)
        return {
            'url': reverse('documentation_card_file', kwargs={'app': card.app, 'card': card.slug}),
            'title': docs_center.text_for(card.title, lang),
            'desc': docs_center.text_for(card.description, lang),
            'icon': card.icon,
            'pdf': True,
            'lang': used_lang if docs_center.is_fallback(used_lang, lang) else None,
        } if _path else None

    shown = set()   # (app, slug) de los manuales que ya tienen tarjeta: en Markdown o sustituidos
    for manual in visible_md:
        key = (manual.app, manual.slug)
        # El manual de un visor solo si ese visor está disponible en el entorno
        viewer_ui = docs_center.VIEWER_UI_MANUALS.get(key)
        if viewer_ui and viewer_ui not in available_viewers:
            continue
        if key in docs_center.MOBILE_MANUALS:
            group = 'mobile'
        elif manual.is_core:
            group = 'admin' if manual.audience in ('staff', 'superuser') or manual.app in admin_core else 'viewer'
        else:
            group = 'plugins'
        override = overrides.pop(key, None)
        entry = pdf_card(override) if override else None
        if entry:
            # El PDF del entorno (p. ej. su manual de gvSIG Mapps) en el sitio del manual que sustituye
            md_cards['mobile' if group == 'mobile' else override.group].append(entry)
        elif manual.external:
            # Se lee en la web pública, en el idioma del usuario (T35)
            md_cards[group].append({
                'url': docs_center.public_url(manual, lang=lang),
                'title': docs_center.text_for(manual.title, lang),
                'desc': docs_center.text_for(manual.description, lang),
                'icon': manual.icon,
                'external': True,
            })
        else:
            shown_lang = manual.shown_lang(lang)
            md_cards[group].append({
                'url': reverse('documentation_manual', kwargs={'app': manual.app, 'manual': manual.slug}),
                'title': docs_center.text_for(manual.title, lang),
                'desc': docs_center.text_for(manual.description, lang),
                'icon': manual.icon,
                'lang': shown_lang if docs_center.is_fallback(shown_lang, lang) else None,
            })
        shown.add(key)

    # Tarjetas propias y overrides de manuales que aquí no se muestran en Markdown
    for card in env_cards:
        if card.replaces and card.replaces not in overrides:
            continue    # ya colocado en el sitio de su manual
        entry = pdf_card(card)
        if entry:
            md_cards[card.group].append(entry)
            if card.replaces:
                shown.add(card.replaces)

    # Los PDF antiguos del core no se muestran si su manual ya tiene tarjeta
    for name, key in docs_center.LEGACY_PDF_EQUIVALENTS.items():
        if key in shown:
            if name == 'admin':
                admin = None
            elif name == 'viewer':
                viewer = None
            elif name == 'spaviewer':
                spaviewer = None
            elif name == 'mobile':
                mobile = None

    response = {
        'plugin_manuals': plugin_manuals,
        'md_viewer_manuals': md_cards['viewer'],
        'md_admin_manuals': md_cards['admin'],
        'md_plugin_manuals': md_cards['plugins'],
        'md_mobile_manuals': md_cards['mobile'],
        'faq_url': reverse('documentation_faq') if docs_center.visible_faq(request.user) else None,
        'whats_new_url': _whats_new_url(request),
    }
    
    if admin:
        response['admin'] = admin
    if viewer:
        response['viewer'] = viewer
    if spaviewer:
        response['spaviewer'] = spaviewer
    if mobile:
        response['mobile'] = mobile
        
    return render(request, 'documentation.html', response)

def do_save_shared_view(pid, description, view_state, expiration, user, internal = False, url = False):
    
    if url:
        shared_url = url
        name = url.split('/')[-1]
    else:
        name = datetime.date.today().strftime("%Y%m%d") + get_random_string(length=32)
        shared_url = settings.BASE_URL + '/gvsigonline/core/load_shared_view/' + name

    try:
        shared_project = SharedView.objects.get(name = name)
        shared_project.expiration_date = expiration

    except:

        shared_project = SharedView(
            name=name,
            project_id=pid,
            description=description,
            url=shared_url,
            state=view_state,
            expiration_date=expiration,
            created_by=user.username,
            internal=internal
        )
        
    shared_project.save()

    return shared_project

@public_api_throttle()
def create_shared_view(request):
    if request.method == 'POST':

        name = datetime.date.today().strftime("%Y%m%d") + get_random_string(length=32)
        shared_url = settings.BASE_URL + '/gvsigonline/core/load_shared_view/' + name
        response = {
            'shared_url': shared_url
        }
        return HttpResponse(json.dumps(response, indent=4), content_type='folder/json')

#@login_required(login_url='/gvsigonline/auth/login_user/')
@public_api_throttle()
def save_shared_view(request):
    if request.method == 'POST':
        pid = int(request.POST.get('pid'))
        if not core_utils.can_read_project(request, pid):
            return HttpResponse(json.dumps({'result': 'illegal_operation', 'shared_url': ''}, indent=4), content_type='folder/json')
        #emails = request.POST.get('emails')
        description = request.POST.get('description')
        view_state = request.POST.get('view_state')
        
        if request.POST.get('checked') == 'false':
            expiration_date = datetime.datetime.now() + datetime.timedelta(days = settings.SHARED_VIEW_EXPIRATION_TIME)
        else:
            expiration_date = datetime.datetime.max
        
        if request.POST.get('shared_url'):
            shared_url = request.POST.get('shared_url')
            do_save_shared_view(pid, description, view_state, expiration_date, request.user, False, shared_url)
        else:
            shared_view = do_save_shared_view(pid, description, view_state, expiration_date, request.user)
            shared_url = shared_view.url
        #for email in emails.split(';'):
        #    send_shared_view(email, shared_url)
        response = {
            'shared_url': shared_url
        }
        return HttpResponse(json.dumps(response, indent=4), content_type='folder/json')
    
def send_shared_view(destination, shared_url):
    if gvsigol.settings.EMAIL_BACKEND_ACTIVE:       
        subject = _('Shared view')
        
        body = _('Shared view') + ':\n\n'   
        body = body + '  - ' + _('Link') + ': ' + shared_url + '\n'
        
        toAddress = [destination]           
        fromAddress = gvsigol.settings.EMAIL_HOST_USER
        
        print('Restore message: ' + body)
        try:
            send_mail(subject, body, fromAddress, toAddress, fail_silently=False)
        except Exception as e:
            print(e.smtp_error)
            pass

@cache_control(max_age=86400)
@public_api_throttle()
def load_shared_view(request, view_name):
    try:
        shared_view = SharedView.objects.get(name__exact=view_name)
        project = Project.objects.get(id=shared_view.project_id)
        if shared_view.internal and not request.user.is_superuser:
            raise PermissionDenied
        if not (project.is_public or request.user.is_authenticated):
            shared_url = settings.BASE_URL + '/gvsigonline/auth/login_user/?next=/gvsigonline/core/load_shared_view/' + view_name
            return redirect(shared_url)
        if not project.is_public and not core_utils.can_read_project(request, project):
            return render(request, 'illegal_operation.html', {})

        plugins_config = core_utils.get_plugins_config()
        enabled_plugins = core_utils.get_enabled_plugins(project)
        response = render(request, 'viewer.html', {
            'has_image': bool(project.image),
            'supported_crs': core_utils.get_supported_crs(),
            'project': project,
            'project_logo': project.logo_url,
            'project_image': project.image_url,
            'pid': project.id,
            'extra_params': json.dumps(request.GET),
            'plugins_config': plugins_config,
            'enabled_plugins': enabled_plugins,
            'is_shared_view': True,
            'shared_view_name': shared_view.name,
            'main_page': settings.LOGOUT_REDIRECT_URL,
            'is_viewer_template': True,
            'viewer_default_crs': project.viewer_default_crs
            }
        )

        #Expira la caché cada día
        tomorrow = datetime.datetime.now() + datetime.timedelta(days = 1)
        tomorrow = datetime.datetime.replace(tomorrow, hour=0, minute=0, second=0)
        expires = datetime.datetime.strftime(tomorrow, "%a, %d-%b-%Y %H:%M:%S GMT")
        response.set_cookie('key', expires = expires)

        return response

    except Exception:
        return redirect('not_found_sharedview')

def _can_delete_shared_view(user, shared_view):
    """Borra una vista compartida quien la creó o un superusuario."""
    return user.is_superuser or shared_view.created_by == user.username


@login_required()
@staff_required
def shared_view_list(request):

    shared_view_list = SharedView.objects.filter(internal=False)

    shared_views = []
    for sv in shared_view_list:
        shared_view = {}
        shared_view['id'] = sv.id
        shared_view['url'] = sv.url
        shared_view['expiration_date'] = sv.expiration_date
        shared_view['description'] = sv.description
        shared_view['can_delete'] = _can_delete_shared_view(request.user, sv)
        shared_views.append(shared_view)

    response = {
        'shared_views': shared_views
    }
    return render(request, 'shared_view_list.html', response)

@login_required()
@staff_required
def shared_view_delete(request, svid):
    if request.method == 'POST':
        shared_view = SharedView.objects.get(id=int(svid))
        if not _can_delete_shared_view(request.user, shared_view):
            return HttpResponseForbidden()
        shared_view.delete()

        response = {
            'deleted': True
        }
        return HttpResponse(json.dumps(response, indent=4), content_type='project/json')

@public_api_throttle()
def not_found_sharedview(request):
    response = render(request, 'not_found_sharedview.html', {})
    response.status_code = 404
    return response

def _project_clone_to_datastore(project, new_project_name, title, target_datastore, clone_conf=None):
    """
    Clona el proyecto sobre un workspace y datastore existentes, sin crear esquemas
    ni copiar tablas: cada capa vectorial clonada apunta a la tabla o vista del mismo
    nombre en el datastore de destino (CloneConf.LAYER_REPOINT).
    Antes hay que comprobar el destino con services_utils.check_clone_to_datastore.
    """
    if not clone_conf:
        clone_conf = CloneConf()
    clone_conf.vector_lyrs = CloneConf.LAYER_REPOINT
    clone_conf.copy_data = False
    new_project = None
    gs = geographic_servers.get_instance().get_server_by_id(target_datastore.workspace.server.id)
    try:
        new_project = project.clone(target_datastore=target_datastore, name=new_project_name, title=title, clone_conf=clone_conf)
        gs.reload_nodes()
        return new_project
    except Exception:
        if clone_conf.clean_on_failure:
            # el workspace y el datastore no se tocan: solo se borra lo creado al clonar
            try:
                if new_project:
                    lyr_groups = [prj_lg.layer_group for prj_lg in new_project.projectlayergroup_set.filter(baselayer_group=False)]
                    new_project.delete()
                    for lyr_group in lyr_groups:
                        for lyr in lyr_group.layer_set.all():
                            try:
                                gs.deleteResource(target_datastore.workspace, target_datastore, lyr)
                            except Exception:
                                logger.exception("Could not delete cloned layer %s", lyr.name)
                            lyr.delete()
                        gs.deleteGeoserverLayerGroup(lyr_group)
                        lyr_group.delete()
                    gs.setDataRules()
                gs.reload_nodes()
            except Exception:
                logger.exception("Could not clean_on_failure")
        raise

def _project_clone(project, new_project_name, title, target_server, target_workspace_name, target_datastore_name, username, clone_conf=None):
    if not clone_conf:
        clone_conf = CloneConf()
    if target_server.frontend_url.endswith("/"):
        uri = target_server.frontend_url + target_workspace_name
    else:
        uri = target_server.frontend_url + "/" + target_workspace_name

    values = {
        "name": target_workspace_name,
        "description": target_workspace_name + " ws",
        "uri": uri,
        "wms_endpoint": target_server.getWmsEndpoint(target_workspace_name),
        "wfs_endpoint": target_server.getWfsEndpoint(target_workspace_name),
        "wcs_endpoint": target_server.getWcsEndpoint(target_workspace_name),
        "wmts_endpoint": target_server.getWmtsEndpoint(target_workspace_name),
        "cache_endpoint": target_server.getCacheEndpoint(target_workspace_name)
    }
    try:
        target_workspace = None
        datastore = None
        new_project = None
        target_workspace = services_utils.create_workspace(target_server.id, target_workspace_name, uri, values, username)
        if not target_workspace:
            raise Exception('Error creating target workspace')
        datastore = services_utils.create_datastore(username, target_datastore_name, target_workspace)
        new_project = project.clone(target_datastore=datastore, name=new_project_name, title=title, clone_conf=clone_conf)
        server = geographic_servers.get_instance().get_server_by_id(datastore.workspace.server.id)
        server.reload_nodes()
        return new_project
    except Exception as e:
        if clone_conf.clean_on_failure:
            try:
                if target_workspace:
                    if datastore:
                        services_utils._workspace_delete(target_workspace, delete_data=True)
                    else:
                        services_utils._workspace_delete(target_workspace, delete_data=False)
                    if datastore:
                        gs = geographic_servers.get_instance().get_server_by_id(datastore.workspace.server.id)
                    else:
                        gs = None
                
                    if new_project:
                        lyr_groups = [prj_lg.layer_group for prj_lg in new_project.projectlayergroup_set.filter(baselayer_group=False)]
                        new_project.delete()
                        for lyr_group in lyr_groups:
                            if gs:
                                gs.deleteGeoserverLayerGroup(lyr_group)
                            lyr_group.delete()

                        gs.setDataRules()
                    gs.reload_nodes()
            except:
                logger.exception("Could not clean_on_failure")
                pass
        raise

@login_required()
@superuser_required
def project_clone(request, pid):
    try:
        if request.user.is_superuser:
            project = Project.objects.get(id=int(pid))
        else:
            project = Project.objects.get(id=int(pid), created_by__exact=request.user.username)
    except:
        project = None
    if request.method == 'POST':
        form = CloneProjectForm(request.POST)
        if form.is_valid():
            if not project:
                form.add_error(None, _('Operation not allowed on project: ')+str(pid))
            name = form.cleaned_data.get('project_name')
            title = form.cleaned_data.get('project_title')
            target_workspace_name = form.cleaned_data.get('target_workspace')
            target_datastore_name = form.cleaned_data.get('target_datastore')
            target_server = form.cleaned_data.get('target_server')
            copy_data = form.cleaned_data.get('copy_data')
            permission_choice = form.cleaned_data.get('permission_choice')
            target_mode = form.cleaned_data.get('target_mode')
            existing_datastore = form.cleaned_data.get('existing_datastore')

            if project and target_mode == CloneProjectForm.TARGET_EXISTING:
                clone_errors = services_utils.check_clone_to_datastore(project, existing_datastore)
                for clone_error in clone_errors:
                    form.add_error(None, clone_error)
                if not clone_errors:
                    clone_conf = CloneConf(copy_data=False, permissions=permission_choice,
                                           vector_lyrs=CloneConf.LAYER_REPOINT)
                    try:
                        if _project_clone_to_datastore(project, name, title, existing_datastore, clone_conf):
                            messages.add_message(request, messages.INFO, _('The project was successfully cloned.'))
                            return redirect('project_update', pid=project.id)
                    except Exception as e:
                        logger.exception("Error cloning project %s to datastore %s", project.name, existing_datastore)
                        form.add_error(None, _('Error cloning the project: {error}').format(error=str(e)))
            elif project:
                clone_conf = CloneConf(copy_data=copy_data, permissions=permission_choice)

                if _project_clone(project,
                               name,
                               title,
                               target_server,
                               target_workspace_name,
                               target_datastore_name,
                               request.user.username,
                               clone_conf):
                    messages.add_message(request, messages.INFO, _('The project was successfully cloned.'))
                    return redirect('project_update', pid=project.id)
    else:
        form = CloneProjectForm()
        if not project:
            form.add_error(None, _('Operation not allowed on project: ')+str(pid))
    servers = Server.objects.all()
    return render(request, 'project_clone.html', {'form': form, 'servers': servers, 'project': project})

@superuser_required
def project_permissions_to_layer(request, pid):
    """
    Add read permissions on all the layers belonging to the layer groups of the project
    for all the user groups of the project.
    """
    if request.POST:
        try:
            print(request.POST.get("usergroups[]"))
            print(request.POST.get("is_public"))
            project = Project.objects.get(pk=pid)
            roles = project.projectrole_set.all().values_list('role', flat=True)
            last_server_id = None
            for prlg in project.projectlayergroup_set.all():
                for layer in prlg.layer_group.layer_set.filter(external=False):
                    for role in roles:
                        if not LayerReadRole.objects.filter(layer=layer, role=role).exists():
                            lyr_role = LayerReadRole()
                            lyr_role.layer = layer
                            lyr_role.role = role
                            lyr_role.save()
                    if layer.datastore.workspace.server_id != last_server_id:
                        last_server_id = layer.datastore.workspace.server_id
                        server = geographic_servers.get_instance().get_server_by_id(last_server_id)
                    read_roles = LayerReadRole.objects.filter(layer=layer).values_list('role', flat=True)
                    server.setLayerDataRules(layer, read_roles, None)
            return JsonResponse({"status": "success"})
        except Project.DoesNotExist:
            return JsonResponse({"status": "error"}, status=404)
        except:
            return JsonResponse({"status": "error"}, status=500)
    return JsonResponse({"status": "error"}, status=400)

@superuser_required
def extend_permissions_to_layer(request):
    """
    Add read permissions on all the layers belonging to the provided layer groups
    for all the provided user groups.
    """
    if request.POST:
        try:
            assigned_read_roles = []
            public_project = (request.POST.get("is_public") == 'true')
            for key in request.POST.getlist("usergroups[]", []):
                assigned_read_roles.append(key[len('usergroup-'):])
            assigned_layergroups = request.POST.getlist("layergroups[]", [])
            # not used for the moment
            #is_public = request.POST.get("is_public")
            last_server_id = None
            for layergroup in LayerGroup.objects.filter(pk__in=assigned_layergroups):
                for layer in layergroup.layer_set.filter(external=False):
                    if public_project:
                        layer.public = True
                        layer.save()
                    for role in assigned_read_roles:
                        if not LayerReadRole.objects.filter(layer=layer, role=role).exists():
                            lyr_read_role = LayerReadRole()
                            lyr_read_role.layer = layer
                            lyr_read_role.role = role
                            lyr_read_role.save()
                    if layer.datastore.workspace.server_id != last_server_id:
                        last_server_id = layer.datastore.workspace.server_id
                        server = geographic_servers.get_instance().get_server_by_id(last_server_id)
                    read_roles = LayerReadRole.objects.filter(layer=layer).values_list('role', flat=True).distinct()
                    server.setLayerDataRules(layer, read_roles, None)
            return JsonResponse({"status": "success"})
        except Project.DoesNotExist:
            return JsonResponse({"status": "error"}, status=404)
        except:
            logger.exception("")
            return JsonResponse({"status": "error"}, status=500)
    return JsonResponse({"status": "error"}, status=400)

@login_required()
@staff_required
def application_list(request):

    application_list = None
    if request.user.is_superuser:
        application_list = Application.objects.all()
    else:
        application_list = Application.objects.filter(created_by__exact=request.user.username)

    applications = []
    for app in application_list:
        application = {}
        application['id'] = app.id
        application['name'] = app.name
        application['title'] = app.title
        application['description'] = app.description
        application['url'] = app.url
        application['is_public'] = app.is_public
        application['listed'] = app.listed
        applications.append(application)

    response = {
        'applications': applications
    }
    return render(request, 'application_list.html', response)

@login_required()
@staff_required
def application_add(request):
    if request.method == 'POST':
        name = request.POST.get('application-name')

        name = re.sub(r'[^a-zA-Z0-9_\- ]', r'', name)
        name = re.sub(' ','',name)

        title = request.POST.get('application-title')
        description = request.POST.get('application-description')
        url = request.POST.get('application-url')
        conf = request.POST.get('application-conf')

        is_public = False
        if 'is_public' in request.POST:
            is_public = True

        has_image = False
        if 'application-image' in request.FILES:
            has_image = True

        assigned_roles = []
        for key in request.POST:
            if 'usergroup-' in key:
                assigned_roles.append(key[len('usergroup-'):])

        groups = None
        if request.user.is_superuser:
            groups = auth_backend.get_all_roles_details(exclude_system=True)
        else:
            groups = get_primary_user_role_details(request)

        if name == '':
            message = _('You must enter an application name')
            return render(request, 'application_add.html', {'message': message, 'groups': groups})

        if _valid_projectname_regex.search(name) == None:
            message = _("Invalid application name: '{value}'. Identifiers must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers").format(value=name)
            return render(request, 'application_add.html', {'message': message, 'groups': groups})

        if Application.objects.filter(name=name).exists():
            message = _('Application name already exists')
            return render(request, 'application_add.html', {'message': message, 'groups': groups})

        app = Application(
            name = name,
            title = title,
            description = description,
            url = url,
            conf = conf,
            created_by = request.user.username,
            is_public = is_public,
            listed = core_utils.listed_from_post(request.POST, is_public)
        )
        app.save()
        
        if has_image:
            app.image = request.FILES['application-image']
            app.save()

        roles = auth_backend.get_all_roles()
        for assigned_role in assigned_roles:
            if assigned_role in roles:
                app_role = ApplicationRole(
                    application = app,
                    role = assigned_role
                )
                app_role.save()

        app_role = ApplicationRole(
            application = app,
            role = 'admin'
        )
        app_role.save()

        return redirect('application_list')

    else:
        roles = None
        if request.user.is_superuser:
            roles = auth_backend.get_all_roles_details(exclude_system=True)
        else:
            roles = get_primary_user_role_details(request)

        return render(request, 'application_add.html', {'groups': roles})


@login_required()
@staff_required
def application_update(request, appid):
    # Como al eliminarla: quien la creó o un superusuario (la lista ya filtra así)
    if not (request.user.is_superuser or
            Application.objects.filter(id=int(appid), created_by__exact=request.user.username).exists()):
        return forbidden_view(request)
    if request.method == 'POST':
        name = request.POST.get('application-name')
        title = request.POST.get('application-title')
        description = request.POST.get('application-description')
        url = request.POST.get('application-url')
        conf = request.POST.get('application-conf')

        is_public = False
        if 'is_public' in request.POST:
            is_public = True

        assigned_roles = []
        for key in request.POST:
            if 'usergroup-' in key:
                assigned_roles.append(key[len('usergroup-'):])

        has_image = False
        if 'application-image' in request.FILES:
            has_image = True

        app = Application.objects.get(id=int(appid))

        name = re.sub(r'[^a-zA-Z0-9_\- ]', r'', name)
        name = re.sub(' ','',name)

        app.name = name
        app.title = title
        app.description = description
        app.url = url
        app.conf = conf
        app.is_public = is_public
        app.listed = core_utils.listed_from_post(request.POST, is_public, app.listed)
        
        if has_image:
            app.image = request.FILES['application-image']

        app.save()

        ApplicationRole.objects.filter(application_id=app.id).delete()
        roles = auth_backend.get_all_roles()
        for role in assigned_roles:
            if role in roles:
                app_role = ApplicationRole(
                    application = app,
                    role = role
                )
                app_role.save()

        app_role = ApplicationRole(
            application = app,
            role = 'admin'
        )
        app_role.save()

        return redirect('application_list')

    else:
        app = Application.objects.get(id=int(appid))
        roles = core_utils.get_all_roles_checked_by_application(app)
        
        return render(request, 'application_update.html', {
            'appid': appid, 
            'application': app,
            'groups': roles,
            'superuser' : is_superuser(request.user)
        })


@login_required()
@staff_required
def application_delete(request, appid):
    if request.method == 'POST':
        try:
            if request.user.is_superuser:
                app = Application.objects.get(id=int(appid))
            else:
                app = Application.objects.get(id=int(appid), created_by__exact=request.user.username)
            app.delete()
            response = {
                'deleted': True
            }
            return HttpResponse(json.dumps(response, indent=4), content_type='application/json')
        except:
            logger.exception("Error deleting application")
            return HttpResponseForbidden({"deleted": False, "error": "Not allowed"})


def _landing_shortcuts(request, response):
    items = []
    if ServiceUrl.objects.exists():
        items.append({
            'title': _('Mapping services'),
            'description': _('Look up OGC services available'),
            'url': reverse('ogc_services'),
            'icon': 'fa-globe',
            'external': False,
        })
    if response.get('show_public_layers') and core_utils.get_public_layer_catalog():
        items.append({
            'title': _('Public layers'),
            'description': _('Geographic data published in the public viewers'),
            'url': reverse('public_layers'),
            'icon': 'fa-clone',
            'external': False,
        })
    return items + list(response.get('landing_shortcuts', []))

def default_index(request, template="index.html", response=None):
    if response is None:
        response = {}
    if settings.USE_SPA_PROJECT_LINKS and settings.FRONTEND_REDIRECT_URL:    
        return redirect(settings.FRONTEND_REDIRECT_URL)
    else:
        if 'public_items' not in response:
            from gvsigol_core.utils import get_public_items_ordered
            response['public_items'] = get_public_items_ordered()
        response['landing_shortcuts'] = _landing_shortcuts(request, response)
        return render(request, template, response)
