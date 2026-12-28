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
@author: Cesar Martinez <cmartinez@scolab.es>
'''

import ast
from datetime import datetime, timedelta
import copy
import json
import logging
import os
import random
import re
import string
import urllib.request, urllib.parse, urllib.error
import xmltodict
from django.db import transaction

from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.urls import reverse
from django.http import HttpResponseRedirect, HttpResponseBadRequest, HttpResponseNotFound, HttpResponse, HttpResponseForbidden, StreamingHttpResponse
from django.http import JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext as _, gettext_lazy, gettext

from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_safe, require_POST, require_GET
from django.utils.html import escape, strip_tags
from urllib.parse import urlparse
import zipfly
from owslib.util import Authentication
from owslib.wms import WebMapService
from owslib.wmts import WebMapTileService
import requests
from requests_futures.sessions import FuturesSession

from gvsigol.basetypes import BackendNotAvailable

from .backend_postgis import Introspect
from .backend_postgis import SqlFrom, SqlField, SqlJoinFields, prepare_sqlview_select_fields, SqlViewFieldError
from .forms_geoserver import CreateFeatureTypeForm
from .forms_services import ServerForm, SqlViewForm, WorkspaceForm, DatastoreForm, LayerForm, LayerUpdateForm, DatastoreUpdateForm, ExternalLayerForm, ServiceUrlForm, ConnectionForm, ConnectionUpdateForm
from gdaltools import gdalsrsinfo
from . import geographic_servers
from gvsigol import settings
from gvsigol.settings import FILEMANAGER_DIRECTORY, LANGUAGES, INSTALLED_APPS, WMS_MAX_VERSION, WMTS_MAX_VERSION, BING_LAYERS
from gvsigol.settings import MOSAIC_DB
from gvsigol_auth.utils import superuser_required, staff_required, get_primary_user_role, ascii_norm_username
from gvsigol_auth import auth_backend
from gvsigol_core import utils as core_utils
from gvsigol_core import ai_assist
from gvsigol_core.views import forbidden_view
from gvsigol_core.models import Project, ProjectRole
from gvsigol_core.models import ProjectLayerGroup
from gvsigol_symbology.models import Style
from gvsigol_core.views import not_found_view
from gvsigol_services.backend_resources import resource_manager
from gvsigol_services.models import LayerResource, TriggerProcedure, Trigger, LayerReadRole, LayerWriteRole
import gvsigol_services.tiling_service as tiling_service
from .models import LayerFieldEnumeration, SqlView
from .models import Workspace, Datastore, LayerGroup, Layer, Enumeration, EnumerationItem, \
    LayerLock, Server, Node, ServiceUrl, LayerGroupRole, LayerTopologyConfiguration, Connection, ConnectionRole, \
    ConnectionTrigger, LayerConnectionTrigger, DatastoreRole, DownloadClipLayer
from .rest_geoserver import RequestError
from . import rest_geoserver
from . import rest_geowebcache as geowebcache
from . import signals
from . import utils
from . import url_safety
from . import basemap_catalog
from . import db_trash
from .models import TrashedResource
from . import layer_effects
from . import detailed_info as detailed_info_utils
import psycopg2
from psycopg2 import sql

from actstream import action
from gvsigol_statistics.events import record_event, VERB_LAYER, CHANNEL_CLASSIC
from actstream.models import Action
from django_sendfile import sendfile
from gvsigol_services.backend_geoserver import _valid_sql_name_regex
from lxml import html
from django.contrib import messages
from gvsigol_services import download_clip
from gvsigol_services import unit_catalog
from gvsigol_services import layer_history


from . import tasks
import time
from django.core import serializers as serial
from django.db.models import Max, Q
from gvsigol_auth.signals import role_deleted
from django.views.decorators.cache import never_cache

from collections import defaultdict
import json
import os
import ast

from django.conf import settings
from .utils import paginate
from django.db.models import Q
from gvsigol_core.public_api.throttling import public_api_throttle

logger = logging.getLogger("gvsigol")

_valid_name_regex=re.compile("^[a-zA-Z_][a-zA-Z0-9_]*$")

CONNECT_TIMEOUT = 3.05
READ_TIMEOUT = 30


def role_deleted_handler(sender, **kwargs):
    try:
        role = kwargs['role']
        LayerReadRole.objects.filter(role=role).delete()
        LayerWriteRole.objects.filter(role=role).delete()
        # El resto de permisos por rol: si no, quedan huérfanos y un rol nuevo con el mismo nombre
        # los heredaría
        from gvsigol_services.models import LayerManageRole, ConnectionTriggerRole
        LayerManageRole.objects.filter(role=role).delete()
        LayerGroupRole.objects.filter(role=role).delete()
        DatastoreRole.objects.filter(role=role).delete()
        ConnectionRole.objects.filter(role=role).delete()
        ConnectionTriggerRole.objects.filter(role=role).delete()
    except Exception as e:
        print(e)
        pass

def connect_signals():
    role_deleted.connect(role_deleted_handler)

connect_signals()


@login_required()
@require_safe
@superuser_required
def server_list(request):
    response = {
        'servers': list(Server.objects.values())
    }
    return render(request, 'server_list.html', response)

@login_required()
@superuser_required
@require_http_methods(["GET", "POST", "HEAD"])
def server_add(request):
    if request.method == 'POST':
        form = ServerForm(request.POST)
        if form.is_valid():
            # save it on DB if successfully created
            server = Server(**form.cleaned_data)
            server.save()

            if len(Server.objects.all()) == 1:
                server.default = True
                server.save()

            elif len(Server.objects.all()) > 1:
                if form.cleaned_data['default'] == True:
                    for s in Server.objects.all():
                        s.default = False
                        s.save()
                    server.default = True
                    server.save()


            nodes = json.loads(request.POST.get('nodes'))
            for n in nodes:
                node = Node(
                    server = server,
                    status = n.get('status', 'active'),
                    url = n['url'],
                    is_master = n['is_master']
                )
                node.save()

            master_list = Node.objects.filter(server=server, is_master=True)
            if master_list.count() == 0:
                node_list = Node.objects.filter(server=server)
                if node_list.count() > 0:
                    node_list[0].is_master = True
                    node_list[0].save()
                else:
                    # if no nodes are created, set the first one as master
                    node = Node(
                        server = server,
                        status = 'active',
                        url = server.frontend_url,
                        is_master = True
                    )
                    node.save()

            geographic_servers.get_instance().add_server(server)
            return HttpResponseRedirect(reverse('server_list'))

    else:
        name = 'server_' + ''.join(random.choice(string.ascii_uppercase) for i in range(6))
        form = ServerForm(initial={'name': name})

    return render(request, 'server_add.html', {'form': form})

@login_required()
@require_POST
@superuser_required
def server_delete(request, svid):
    try:

        sv_object = Server.objects.get(id=svid)
        gs = geographic_servers.get_instance().get_server_by_id(svid)

        for ws in Workspace.objects.filter(server_id=sv_object.id):
            if gs.deleteWorkspace(ws):
                datastores = Datastore.objects.filter(workspace_id=ws.id)
                for ds in datastores:
                    layers = Layer.objects.filter(external=False).filter(datastore_id=ds.id)
                    for l in layers:
                        gs.deleteLayerStyles(l)
                ws.delete()

            else:
                return HttpResponseBadRequest()

        for n in Node.objects.filter(server_id=sv_object.id):
            n.delete()

        sv_object.delete()
        return HttpResponseRedirect(reverse('server_list'))

    except Exception as e:
        logger.exception("Error deleting server: " + str(e))
        return HttpResponseNotFound(str(e) )


@login_required()
@superuser_required
def server_update(request, svid):
    if request.method == 'POST':
        title = request.POST.get('server_title')
        description = request.POST.get('server_description')
        frontend_url = request.POST.get('server_frontend_url')
        user = request.POST.get('server_user')
        password = request.POST.get('server_password')

        server = Server.objects.get(id=int(svid))

        old_frontend_url = server.frontend_url

        if 'default' in request.POST:
            for s in Server.objects.all():
                s.default = False
                s.save()
            server.default = True
            server.save()

        server.title = title
        server.description = description
        server.frontend_url = frontend_url
        server.user = user
        # El formulario no muestra la contraseña guardada: si se deja vacía, se conserva
        if password:
            server.password = password
        server.save()

        workspaces = Workspace.objects.filter(server_id=server.id)
        for ws in workspaces:
            ws.uri = ws.uri.replace(old_frontend_url, frontend_url)
            ws.wms_endpoint = ws.server.getWmsEndpoint(ws.name)
            ws.wfs_endpoint = ws.server.getWfsEndpoint(ws.name)
            ws.wcs_endpoint = ws.server.getWcsEndpoint(ws.name)
            ws.wmts_endpoint = ws.server.getWmtsEndpoint(ws.name)
            ws.cache_endpoint = ws.server.getCacheEndpoint(ws.name)
            ws.save()

        for n in Node.objects.filter(server=server):
            n.delete()

        json_nodes = json.loads(request.POST.get('nodes'))
        for n in json_nodes:
            node = Node(
                server = server,
                status = n['status'],
                url = n['url'],
                is_master = n['is_master']
            )
            node.save()
        geographic_servers.reset_instance()
        return redirect('server_list')

    else:
        server = Server.objects.get(id=int(svid))
        nodes = []
        for n in Node.objects.filter(server_id=server.id):
            node = {
                'id': n.id,
                'status': n.status,
                'url': n.url,
                'is_master': n.is_master,
                'exists': True
            }
            nodes.append(node)

        return render(request, 'server_update.html', {'svid': svid, 'server': server, 'nodes': json.dumps(nodes)})

@login_required()
@require_POST
@superuser_required
def get_server(request, svid):
    try:
        s = Server.objects.get(id=svid)

        server = {}
        server['name'] = s.name
        server['title'] = s.title
        server['description'] = s.description
        server['type'] = s.type
        server['frontend_url'] = s.frontend_url

        response = {
            'server': server
        }

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')

    except:
        return HttpResponseNotFound('<h1>Server not found{0}</h1>'.format(s.name))

@login_required()
@superuser_required
@csrf_exempt
def reload_node(request, nid):
    if request.method == 'POST':
        node = Node.objects.get(id=int(nid))
        gs = geographic_servers.get_instance().get_server_by_id(node.server_id)
        if gs.reload_node(node.url):
            response = {'reloaded': True}
        else:
            response = {'reloaded': False}

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')


@login_required()
@require_safe
@superuser_required
def workspace_list(request):
    # Obtener QuerySet de workspaces
    workspace_qs = Workspace.objects.all().select_related('server').order_by('id')
    
    # Aplicar búsqueda si se proporciona el parámetro 'search'
    search_query = request.GET.get('search', '').strip()
    if search_query:
        workspace_qs = workspace_qs.filter(
            Q(name__icontains=search_query) |
            Q(description__icontains=search_query) |
            Q(uri__icontains=search_query) |
            Q(server__name__icontains=search_query) |
            Q(server__title__icontains=search_query)
        )
    
    # Paginar antes de construir dicts
    page_workspaces, page_ctx = paginate(
        request,
        workspace_qs,
        default_page_size=10,
        max_page_size=200,
        page_param="page",
        page_size_param="page_size",
    )
    
    # Construir lista de diccionarios solo para la página actual
    workspaces = [ {
        'id': w.id,
        'name': w.name,
        'description': w.description,
        'uri': w.uri,
        'is_public': w.is_public,
        'server': w.server.title_name if w.server else ''
        }
        for w in page_workspaces
    ]
    response = {
        'workspaces': workspaces,
        'request': request,
        'search_query': search_query,
        **page_ctx,  # Agrega paginator/page_obj/page_size/etc al template
    }
    return render(request, 'workspace_list.html', response)

@login_required()
@superuser_required
@require_http_methods(["GET", "POST", "HEAD"])
def workspace_add(request):
    if request.method == 'POST':
        form = WorkspaceForm(request.POST)
        if form.is_valid():
            name = form.cleaned_data['name']
            if _valid_name_regex.search(name) == None:
                form.add_error(None, _("Invalid workspace name: '{value}'. Identifiers must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers").format(value=name))
            else:
                form.cleaned_data['is_public'] = form.cleaned_data['is_public'] if form.cleaned_data['is_public'] else False
                if Workspace.objects.filter(name=name).exists():
                    form.add_error(None, _("The workspace '{value}' cannot be created because it already exists.").format(value=name))
                else:
                    gs = geographic_servers.get_instance().get_server_by_id(form.cleaned_data['server'].id)
                    if gs.getWorkspace(name):
                        form.add_error(None, _("The workspace '{value}' cannot be created because that name already exists on the map server and is not in the list.").format(value=name))
                    elif utils.create_workspace(form.cleaned_data['server'].id,
                                           form.cleaned_data['name'],
                                           form.cleaned_data['uri'],
                                           form.cleaned_data,
                                           request.user.username):
                        return HttpResponseRedirect(reverse('workspace_list'))
                    else:
                        form.add_error(None, _("Error: workspace could not be created"))

    else:
        sv = None
        for s in Server.objects.all():
            if s.default:
                sv = s

        if len(Server.objects.all()) > 0:
            if sv == None:
                sv = Server.objects.all()[0]
        form = WorkspaceForm(initial={'server': sv})

    return render(request, 'workspace_add.html', {'form': form})

@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@superuser_required
def workspace_import(request):
    """
    FIXME: Not implemented yet.
    Imports on gvSIG Online an existing workspace and all its depending stores, layers, styles, etc
    """
    if request.method == 'POST':
        #form = None #FIXME
        #if form.is_valid():
        #    #get existing ws and associated resources from Geoserver REST API
        #    pass
        ##
        # get selected ws
        # recursively import the proposed ws
        pass
    else:
        # create empty form
        # FIXME: probably does not work
        server = geographic_servers.get_instance().get_server_by_id(id)
        workspaces = server.get_workspaces()
        workspace_names = [n for n in workspaces['name']]
        querySet = Workspace.objects.all().exclude(name__in=workspace_names)
        response = {
            'workspaces': list(querySet.values())
        }
        return render(request, 'workspace_import.html', response)


@login_required()
@require_POST
@superuser_required
def workspace_delete(request, wsid):
    ws = None
    try:
        ws = Workspace.objects.get(id=wsid)
        utils._workspace_delete(ws, reload_nodes=True)
        return HttpResponseRedirect(reverse('workspace_list'))
    except BackendNotAvailable:
        return HttpResponse('The map server is not available. Try again later or contact the system administrators', status=503)
    except Workspace.DoesNotExist:
        return HttpResponseNotFound('Workspace not found: {0}'.format(wsid))
    except Exception:
        logger.exception("Error deleting workspace")
        ws_name = ws.name if ws else wsid
        return HttpResponse(
            _("The workspace '{value}' could not be deleted from the map server, so it remains in the list.").format(value=ws_name),
            status=409,
        )

@login_required()
@superuser_required
def workspace_update(request, wid):
    if request.method == 'POST':
        uri = request.POST.get('workspace-uri')
        description = request.POST.get('workspace-description')
        isPublic = False
        if 'is_public' in request.POST:
            isPublic = True

        workspace = Workspace.objects.get(id=int(wid))

        workspace.description = description
        workspace.uri = uri
        workspace.is_public = isPublic
        workspace.save()
        return redirect('workspace_list')

    else:
        workspace = Workspace.objects.get(id=int(wid))
        return render(request, 'workspace_update.html', {'wid': wid, 'workspace': workspace})


@login_required()
@require_safe
@staff_required
def datastore_list(request):

    # Obtener QuerySet de datastores
    if request.user.is_superuser:
        datastore_qs = Datastore.objects.all()
    else:
        # Usuario staff: ver sus propios datastores + los que tienen permiso por rol + allow_all
        from gvsigol_services.models import DatastoreRole
        from gvsigol_auth import auth_backend
        user_roles = auth_backend.get_roles(request.user)
        permitted_ds_ids = DatastoreRole.objects.filter(
            role__in=user_roles,
            can_use=True
        ).values_list('datastore_id', flat=True)
        
        datastore_qs = Datastore.objects.filter(
            Q(created_by=request.user.username) |
            Q(id__in=permitted_ds_ids) |
            Q(allow_all=True)
        ).distinct()
    
    # Aplicar búsqueda si se proporciona el parámetro 'search'
    search_query = request.GET.get('search', '').strip()
    if search_query:
        datastore_qs = datastore_qs.filter(
            Q(name__icontains=search_query) |
            Q(description__icontains=search_query) |
            Q(type__icontains=search_query) |
            Q(workspace__name__icontains=search_query)
        )
    
    # Orden estable para paginación
    datastore_qs = datastore_qs.order_by('id')
    
    # Paginar antes de procesar connection_params
    page_datastores, page_ctx = paginate(
        request,
        datastore_qs,
        default_page_size=10,
        max_page_size=200,
        page_param="page",
        page_size_param="page_size",
    )

    # Procesar connection_params solo para la página actual
    for datastore in page_datastores:
        # Usar el nuevo método que soporta ambos modos (legacy y nuevo)
        masked_params = datastore.get_masked_connection_params()
        datastore.connection_params = json.dumps(masked_params)

    response = {
        'datastores': page_datastores,
        'request': request,
        'search_query': search_query,
        **page_ctx,  # Agrega paginator/page_obj/page_size/etc al template
    }
    return render(request, 'datastore_list.html', response)


@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def datastore_add(request):
    if request.method == 'POST':
        post_dict = request.POST.copy()
        type = request.POST.get('type')
        has_errors = False
        if type == 'c_GeoTIFF':
            file = post_dict.get('file')
            try:
                output = gdalsrsinfo(file.replace('file://', ''))
                if output == None or output.__len__() <= 0:
                    has_errors = True
                else:
                    post_dict['connection_params'] = post_dict.get('connection_params').replace('url_replace', file)
            except Exception as e:
                logger.exception(str(e))
                has_errors = True

        if type == 'c_ImageMosaic':
            file = post_dict.get('file')
            try:
                output = file.replace('file://', '')
                if output == None or output.__len__() <= 0:
                    has_errors = True
                else:
                    if file[-1] != '/':
                        file = file + '/'
                    post_dict['connection_params'] = post_dict.get('connection_params').replace('url_replace', file)
            except:
                has_errors = True

            #post_dict['connection_params']['date_regex'] = '(?<=_)[0-9]{8}'
            #post_dict['connection_params']['ele_regex'] = ''

        form = DatastoreForm(post_dict, user=request.user)
        if not has_errors and form.is_valid():
            name = form.cleaned_data['name']
            if _valid_name_regex.search(name) == None:
                form.add_error(None, _("Invalid datastore name: '{value}'. Identifiers must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers").format(value=name))
            elif name.lower() != name:
                form.add_error(None, _("Invalid datastore name: '{value}'. Identifiers must be in lowercase.").format(value=name))
            else:
                ws = form.cleaned_data['workspace']
                
                if type == 'v_PostGIS':
                    # PostGIS: SIEMPRE usa conexión centralizada
                    connection = form.cleaned_data['connection']
                    schema = form.cleaned_data['schema']
                    
                    # Validar nombre del esquema
                    if not schema:
                        form.add_error('schema', _('Schema name is required'))
                    elif not re.match(r'^[a-zA-Z_][a-zA-Z0-9_]*$', schema):
                        form.add_error('schema', _('Invalid schema name. Use only letters, numbers and underscores, starting with a letter or underscore.'))
                    else:
                        # Validar que el usuario tiene derecho a usar este schema
                        # Superusuario: sin restricción
                        # Usuario con can_manage sobre la conexión: sin restricción
                        # Resto: solo puede usar su propio schema ds_<username> o crear uno nuevo
                        if not request.user.is_superuser:
                            _user_roles = auth_backend.get_roles(request.user)
                            _all_user_roles = list(_user_roles) + [request.user.username]
                            _can_manage_conn = (
                                connection.allow_all_manage or
                                connection.created_by == request.user.username or
                                connection.roles.filter(role__in=_all_user_roles, can_manage=True).exists()
                            )
                            if not _can_manage_conn:
                                _user_schema = utils.get_datastore_name(request.user.username)
                                if schema != _user_schema:
                                    # Comprobar si el schema YA EXISTE en la BD
                                    try:
                                        _existing_schemas = connection.get_schemas()
                                        if schema in _existing_schemas:
                                            form.add_error('schema', _('You do not have permission to use this schema. You can only use your own schema ({user_schema}) or create a new one.').format(user_schema=_user_schema))
                                    except Exception:
                                        pass  # Si no podemos consultarlo, dejamos pasar y que el backend decida

                    if not form.errors:
                        try:
                            # Crear el esquema si no existe
                            connection.create_schema_if_not_exists(schema)
                            
                            # Construir connection_params desde la conexión + schema
                            conn_params = connection.get_connection_params()
                            conn_params['schema'] = schema
                            # Añadir extra_params si existen
                            extra = connection.get_extra_params()
                            conn_params.update(extra)
                            connection_params_json = json.dumps(conn_params)
                            
                            # Log para depuración
                            logger.debug(f"Creating datastore with params: {conn_params.get('host')}:{conn_params.get('port')}/{conn_params.get('database')}, schema={schema}")
                            
                            ds = utils.add_datastore(
                                form.cleaned_data['workspace'],
                                form.cleaned_data['type'],
                                form.cleaned_data['name'],
                                form.cleaned_data['description'],
                                connection_params_json,
                                request.user.username
                            )
                            
                            if ds is not None:
                                # Actualizar el datastore para usar el nuevo modelo
                                ds.connection = connection
                                ds.schema = schema
                                ds.legacy_mode = False
                                ds.save()
                                
                                # Guardar permisos del datastore
                                _save_datastore_permissions(request, ds)
                                
                                return HttpResponseRedirect(reverse('datastore_list'))
                            else:
                                logger.error(f"Failed to create datastore. Connection params (masked): host={conn_params.get('host')}, port={conn_params.get('port')}, database={conn_params.get('database')}, schema={schema}, user={conn_params.get('user')}")
                                form.add_error(None, _('Error: Data store could not be created'))
                        except ValueError as e:
                            form.add_error('schema', str(e))
                        except Exception as e:
                            logger.exception("Error creating schema")
                            form.add_error('schema', _('Error creating schema: ') + str(e))
                else:
                    # Otros tipos (GeoTIFF, WMS, ImageMosaic): usar connection_params directamente
                    ds = utils.add_datastore(form.cleaned_data['workspace'],
                                      form.cleaned_data['type'],
                                      form.cleaned_data['name'],
                                      form.cleaned_data['description'],
                                      form.cleaned_data['connection_params'],
                                      request.user.username)
                    if ds is not None:
                        if type == 'c_ImageMosaic':
                            gs = geographic_servers.get_instance().get_server_by_id(ws.server.id)
                            try:
                                gs.uploadImageMosaic(ws, ds)
                                gs.reload_nodes()
                            except Exception as e:
                                pass

                        # Guardar permisos del datastore
                        _save_datastore_permissions(request, ds)
                        
                        return HttpResponseRedirect(reverse('datastore_list'))
                    else:
                        # FIXME: the backend should raise an exception to identify the cause (e.g. datastore exists, backend is offline)
                        form.add_error(None, _('Error: Data store could not be created'))
        else:
            if has_errors:
                form.add_error(None, _('Error: GeoTIFF is not georreferenced'))

    else:
        form = DatastoreForm(user=request.user)
    
    # Obtener roles para la pestaña de permisos
    all_roles = auth_backend.get_all_roles_details(exclude_system=True)
    roles = []
    for role in all_roles:
        role_name = role.get('name') if isinstance(role, dict) else str(role)
        role_info = {
            'name': role_name,
            'description': role.get('description', '') if isinstance(role, dict) else '',
            'use_checked': False,  # Por defecto ninguno seleccionado al crear
            'manage_checked': False
        }
        roles.append(role_info)
    
    return render(request, 'datastore_add.html', {
        'fm_directory': FILEMANAGER_DIRECTORY + "/", 
        'form': form,
        'roles': roles
    })


def _save_datastore_permissions(request, datastore):
    """
    Guarda los permisos de rol para un datastore basándose en los checkboxes del formulario.
    Solo el propietario o superusuario puede hacer esto.
    """
    if not request.user.is_superuser and datastore.created_by != request.user.username:
        return
    
    from gvsigol_services.models import DatastoreRole
    
    # Guardar allow_all y allow_all_manage
    datastore.allow_all = 'allow_all' in request.POST
    datastore.allow_all_manage = 'allow_all_manage' in request.POST
    datastore.save()
    
    # Obtener todos los roles del sistema
    all_roles = auth_backend.get_all_roles_details(exclude_system=True)
    
    for role in all_roles:
        role_name = role.get('name') if isinstance(role, dict) else str(role)
        can_use = f'role_use_{role_name}' in request.POST
        can_manage = f'role_manage_{role_name}' in request.POST
        
        existing_perm = DatastoreRole.objects.filter(
            datastore=datastore,
            role=role_name
        ).first()
        
        if can_use or can_manage:
            if existing_perm:
                # Actualizar permisos existentes
                existing_perm.can_use = can_use
                existing_perm.can_manage = can_manage
                existing_perm.save()
            else:
                # Crear nuevo permiso
                DatastoreRole.objects.create(
                    datastore=datastore,
                    role=role_name,
                    can_use=can_use,
                    can_manage=can_manage
                )
        elif existing_perm:
            # Eliminar permiso si no tiene ninguno de los dos
            existing_perm.delete()


@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def datastore_update(request, datastore_id):
    try:
        datastore = Datastore.objects.get(id=datastore_id)
    except Datastore.DoesNotExist:
        return HttpResponseNotFound('<h1>Datastore not found {0}</h1>'.format(datastore_id))
    if not utils.can_manage_datastore(request.user, datastore):
        return forbidden_view(request)
    
    # Determinar si es modo conexión o legacy
    uses_connection = not datastore.legacy_mode and datastore.connection is not None
    
    if request.method == 'POST':
        form = DatastoreUpdateForm(request.POST, instance=datastore)
        if form.is_valid():
            dstype = datastore.type
            description = form.cleaned_data.get('description')
            
            if uses_connection:
                # Modo conexión: solo actualizar descripción, el resto viene de la conexión
                gs = geographic_servers.get_instance().get_server_by_id(datastore.workspace.server.id)
                
                # Obtener connection_params desde la conexión
                conn_params = datastore.connection.get_connection_params()
                conn_params['schema'] = datastore.schema
                extra = datastore.connection.get_extra_params()
                conn_params.update(extra)
                connection_params = json.dumps(conn_params)
                
                expose_pks_old = gs.datastore_check_exposed_pks(datastore)
                if gs.updateDatastore(datastore.workspace.name, datastore.name,
                                      description, dstype, connection_params):
                    datastore.description = description
                    datastore.connection_params = connection_params
                    datastore.save()
                    expose_pks_new = gs.datastore_check_exposed_pks(datastore)
                    if expose_pks_old != expose_pks_new:
                        for layer in datastore.layer_set.all():
                            gs.reload_featuretype(layer, attributes=True, nativeBoundingBox=True, latLonBoundingBox=True)
                            layer.get_config_manager().refresh_field_conf(include_pks=expose_pks_new)
                            layer.save()
                    gs.reload_nodes()
                    
                    # Procesar permisos de usuarios si es propietario
                    _save_datastore_permissions(request, datastore)
                    
                    return HttpResponseRedirect(reverse('datastore_list'))
                else:
                    form.add_error(None, _("Error updating datastore"))
            else:
                # Modo legacy: actualizar connection_params
                connection_params = form.cleaned_data.get('connection_params')
                
                got_params = json.loads(connection_params)
                if 'passwd' in got_params and got_params['passwd'] == '****':
                    params = json.loads(datastore.connection_params)
                    got_params['passwd'] = params['passwd']
                    connection_params = json.dumps(got_params)

                if 'password' in got_params and got_params['password'] == '****':
                    params = json.loads(datastore.connection_params)
                    got_params['password'] = params['password']
                    connection_params = json.dumps(got_params)

                gs = geographic_servers.get_instance().get_server_by_id(datastore.workspace.server.id)
                expose_pks_old = gs.datastore_check_exposed_pks(datastore)
                if gs.updateDatastore(datastore.workspace.name, datastore.name,
                                      description, dstype, connection_params):
                    datastore.description = description
                    datastore.connection_params = connection_params
                    datastore.save()
                    expose_pks_new = gs.datastore_check_exposed_pks(datastore)
                    if expose_pks_old != expose_pks_new:
                        for layer in datastore.layer_set.all():
                            gs.reload_featuretype(layer, attributes=True, nativeBoundingBox=True, latLonBoundingBox=True)
                            layer.get_config_manager().refresh_field_conf(include_pks=expose_pks_new)
                            layer.save()
                    gs.reload_nodes()
                    
                    # Procesar permisos de usuarios si es propietario
                    _save_datastore_permissions(request, datastore)
                    
                    return HttpResponseRedirect(reverse('datastore_list'))
                else:
                    form.add_error(None, _("Error updating datastore"))
    else:
        if datastore.connection_params:
            params = json.loads(datastore.connection_params)
            if 'passwd' in params:
                params['passwd'] = '****'
            if 'password' in params:
                if params['password'] == '':
                    params['password'] = ''
                else:
                    params['password'] = '****'
            datastore.connection_params = json.dumps(params)
        form = DatastoreUpdateForm(instance=datastore)
    
    # Obtener roles con permisos para este datastore
    from gvsigol_services.models import DatastoreRole
    
    # Obtener permisos actuales por rol
    current_role_permissions = {}
    for dr in DatastoreRole.objects.filter(datastore=datastore):
        current_role_permissions[dr.role] = {
            'use': dr.can_use,
            'manage': dr.can_manage
        }
    
    # Obtener todos los roles del sistema
    all_roles = auth_backend.get_all_roles_details(exclude_system=True)
    
    roles = []
    for role in all_roles:
        role_name = role.get('name') if isinstance(role, dict) else str(role)
        perms = current_role_permissions.get(role_name, {})
        role_info = {
            'name': role_name,
            'description': role.get('description', '') if isinstance(role, dict) else '',
            'use_checked': perms.get('use', False),
            'manage_checked': perms.get('manage', False)
        }
        roles.append(role_info)
    
    return render(request, 'datastore_update.html', {
        'form': form, 
        'datastore_id': datastore_id, 
        'datastore': datastore,
        'workspace_name': datastore.workspace.name,
        'uses_connection': uses_connection,
        'connection': datastore.connection if uses_connection else None,
        'roles': roles
    })

@login_required()
@require_POST
@staff_required
def datastore_delete(request, dsid):
    try:
        ds = Datastore.objects.get(id=dsid)
    except Datastore.DoesNotExist:
        return HttpResponseNotFound('<h1>Datastore not found {0}</h1>'.format(dsid))
    if not utils.can_manage_datastore(request.user, ds):
        return forbidden_view(request)
    try:
        delete_schema = False
        if request.POST.get('delete_schema') == 'true':
            delete_schema = True

        schema_name = ds.get_schema_name()
        if delete_schema and utils.is_protected_database_schema(schema_name):
            return JsonResponse({
                'success': False,
                'error': _(
                    'The schema "%(schema)s" is a protected system schema and '
                    'cannot be deleted. Uncheck the schema deletion option to '
                    'remove the datastore from the platform only.'
                ) % {'schema': schema_name}
            }, status=400)

        if delete_schema:
            sharing = utils.datastores_sharing_schema(ds)
            if sharing:
                return JsonResponse({
                    'success': False,
                    'error': _(
                        'The schema "%(schema)s" is also used by other datastores (%(datastores)s) and '
                        'cannot be deleted. Uncheck the schema deletion option to remove only this datastore.'
                    ) % {'schema': schema_name, 'datastores': ', '.join(str(d) for d in sharing)}
                }, status=400)

        gs = geographic_servers.get_instance().get_server_by_id(ds.workspace.server.id)
        gs.deleteDatastore(ds.workspace, ds, delete_schema=delete_schema)
        utils.delete_datastore_elements(ds, gs=gs)
        return HttpResponseRedirect(reverse('datastore_list'))

    except:
        logger.exception("Error deleting store")
        return HttpResponseBadRequest()



@login_required()
@require_safe
@staff_required
def layer_list(request):
    if request.user.is_superuser:
        layer_qs = Layer.objects.filter(external=False)
        project_list = Project.objects.all()
    else:
        user_roles = auth_backend.get_roles(request)
        layer_qs = (
            Layer.objects.filter(created_by=request.user.username, external=False)
            | Layer.objects.filter(layermanagerole__role__in=user_roles, external=False)
        ).distinct()
        project_list = core_utils.get_user_projects(request, permissions=ProjectRole.PERM_MANAGE)

    # Aplicar búsqueda si se proporciona el parámetro 'search'
    search_query = request.GET.get('search', '').strip()
    if search_query:
        layer_qs = layer_qs.filter(
            Q(name__icontains=search_query) |
            Q(title__icontains=search_query) |
            Q(datastore__name__icontains=search_query) |
            Q(layer_group__name__icontains=search_query) |
            Q(layer_group__title__icontains=search_query)
        )
    
    # Aplicar filtro por proyecto si se proporciona el parámetro 'project_id'
    project_id = request.GET.get('project_id', '').strip()
    selected_project = None
    if project_id and project_id != '__none__':
        try:
            project_id_int = int(project_id)
            # Filtrar capas que pertenecen a layer groups del proyecto
            layer_qs = layer_qs.filter(
                layer_group__projectlayergroup__project_id=project_id_int
            ).distinct()
            # Obtener el proyecto seleccionado para mostrarlo en el template
            selected_project = Project.objects.filter(id=project_id_int).first()
        except (ValueError, TypeError):
            project_id = ''

    # IMPORTANTE: orden estable para paginación
    layer_qs = layer_qs.order_by("id").select_related("datastore", "layer_group", "datastore__workspace")

    # Paginar aquí (antes de construir dicts)
    page_layers, page_ctx = paginate(
        request,
        layer_qs,
        default_page_size=10,  # Reducido para forzar paginación y probar
        max_page_size=200,
        page_param="page",
        page_size_param="page_size",
    )


    lg_ids = [l.layer_group_id for l in page_layers if l.layer_group_id]
    projects_by_lg = defaultdict(list)

    if lg_ids:
        plgs = (
            ProjectLayerGroup.objects
            .filter(layer_group_id__in=lg_ids)
            .select_related("project")
        )
        for plg in plgs:
            title = getattr(plg.project, "title", None)
            if title:
                projects_by_lg[plg.layer_group_id].append(title)

    layers = []
    for l in page_layers:
        layer = {
            "id": l.id,
            "type": l.type,
            "thumbnail_url": l.thumbnail.url.replace(settings.BASE_URL, "") if l.thumbnail else "",
            "name": l.name,
            "title": l.title,
            "datastore_name": l.datastore.name if l.datastore else "",
            "lg_name": l.layer_group.name if l.layer_group else "",
            "lg_title": l.layer_group.title if l.layer_group else "",
            "cached": l.cached,
            "projects": "; ".join(projects_by_lg.get(l.layer_group_id, [])),
        }
        layers.append(layer)

    projects = [{"id": p.id, "name": p.name, "title": p.title} for p in project_list]

    response = {
        "layers": layers,
        "projects": json.dumps(projects),  # Para JavaScript
        "projects_list": projects,  # Para el template (lista de diccionarios)
        "request": request,  
        "search_query": search_query,
        "project_id": project_id if project_id else '',
        "selected_project": selected_project,
        **page_ctx,  # <- agrega paginator/page_obj/page_size/etc al template
    }
    return render(request, "layer_list.html", response)


def _layer_refresh_extent(layer):
    datastore = layer.datastore
    workspace = datastore.workspace
    #server.updateBoundingBoxFromData(layer)
    server = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
    if datastore.type == 'v_PostGIS':
        server.reload_featuretype(layer, attributes=True, nativeBoundingBox=True, latLonBoundingBox=True)
        # restore dynamic grid subsets for gwc layers
        server.set_gwclayer_dynamic_subsets(workspace, layer.name)
        server.reload_nodes()
    (ds_type, layer_info) = server.getResourceInfo(workspace.name, datastore, layer.name, "json")
    utils.set_layer_extent(layer, ds_type, layer_info, server)

@login_required()
@staff_required
def layer_refresh_conf(request, layer_id):
    try:
        layer = Layer.objects.get(pk=layer_id)
        if not utils.can_manage_layer(request, layer):
            return HttpResponseForbidden('{"response": "error"}', content_type='application/json')
        _layer_refresh_extent(layer)
        if layer.type.startswith('v_'):
            server = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
            expose_pks = server.datastore_check_exposed_pks(layer.datastore)
            layer.get_config_manager().refresh_field_conf(include_pks=expose_pks)
        layer.save()
        if layer.type.startswith('v_'):
            i, source_name, schema = layer.get_db_connection()
            with i as conn:
                # ensure the pk sequence has a consistent status
                conn.update_pk_sequences(source_name, schema=schema)
        return JsonResponse({"result": "ok"})
    except:
        logger.exception("Error refreshing layer conf")
        return JsonResponse({"result": "error"}, status=500)
@login_required()
@staff_required
def layer_delete(request, layer_id):
    # «Mover también la tabla a la papelera»: hay que leer la capa antes de borrarla
    table_to_trash = None
    if request.POST.get('trash_table') == 'true':
        layer = Layer.objects.filter(pk=layer_id).select_related('datastore').first()
        if layer and not layer.external and layer.datastore_id:
            table_to_trash = (layer.datastore, layer.source_name or layer.name, layer.title or layer.name)
    try:
        response = layer_delete_operation(request, layer_id)
        if response:
            return response
        if table_to_trash:
            datastore, table, title = table_to_trash
            try:
                # layer_delete_operation ya ha comprobado que el usuario puede gestionar la capa
                db_trash.trash_resource(datastore, table, request.user, layer_title=title,
                                        permission_checked=True)
            except db_trash.TrashError as e:
                return JsonResponse({
                    'status': 'WARNING',
                    'message': _('The layer was deleted, but its table was kept in the database: {error}').format(error=e),
                })
        return HttpResponseRedirect(reverse('datastore_list'))
    except rest_geoserver.FailedRequestError as e:
        if e.status_code == 503:
            msg = _('ERROR can\'t connect with GeoServer')
            data = {
                    'status': 'ERROR',
                    'status_code': 503,
                    'message': msg,
                }
            return HttpResponse(json.dumps(data))
        if e.status_code == 500:
            msg = _('ERROR can\'t remove GeoServer data. Forcing remove from DataBase')
            layer = Layer.objects.get(pk=layer_id)
            if not 'no_thumbnail.jpg' in layer.thumbnail.name:
                if os.path.isfile(layer.thumbnail.path):
                    os.remove(layer.thumbnail.path)
            
            # Limpiar triggers de conexión asociados a la capa
            _cleanup_layer_triggers(layer)
            
            # Limpiar triggers topológicos de la capa
            _cleanup_layer_topology_triggers(layer)

            # Delete linked GeoNetwork metadata before removing the Layer row
            # (LayerMetadata has CASCADE on Layer).
            try:
                signals.layer_deleted.send(sender=None, layer=layer)
            except Exception:
                logger.exception("Error notifying layer_deleted while force-deleting layer %s", layer_id)
            
            Layer.objects.all().filter(pk=layer_id).delete()
            core_utils.toc_remove_layer(layer)

            data = {
                    'status': 'ERROR',
                    'status_code': 500,
                    'message': msg,
                }
            return HttpResponse(json.dumps(data))

        raise rest_geoserver.FailedRequestError(e.status_code, _("Error publishing the layer group. Backend error: {msg}").format(msg=e.get_message()))
    except Exception as e:
        return HttpResponseNotFound('<h1>Error deleting layer: {0}</h1>'.format(layer_id))

@login_required()
@staff_required
def layer_delete_operation(request, layer_id):
    try:
        layer = Layer.objects.get(pk=layer_id)
        if not utils.can_manage_layer(request, layer):
            msg = _('ERROR User is not authorized to perform this operation')
            data = {
                    'status': 'ERROR',
                    'status_code': 403,
                    'message': msg,
                }
            return JsonResponse(data, status=403)
        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        if layer.layer_group.name != '__default__':
            try:
                gs.deleteGeoserverLayerGroup(layer.layer_group)
            except:
                logger.exception("Error deleting layer group")
        gs.deleteResource(layer.datastore.workspace, layer.datastore, layer)
        gs.deleteLayerStyles(layer)
        signals.layer_deleted.send(sender=None, layer=layer)

        if layer.datastore.type == 'c_ImageMosaic':
            got_params = json.loads(layer.datastore.connection_params)
            mosaic_url = got_params["url"].replace("file://", "")
            split_mosaic_url = mosaic_url.split("/")
            mosaic_name = split_mosaic_url[split_mosaic_url.__len__()-1]

            if os.path.isfile(mosaic_url + "/" + mosaic_name + ".properties"):
                os.remove(mosaic_url + "/" + mosaic_name + ".properties")
            if os.path.isfile(mosaic_url + "/sample_image.dat"):
                os.remove(mosaic_url + "/sample_image.dat")

            host = MOSAIC_DB['host']
            port = MOSAIC_DB['port']
            dbname = MOSAIC_DB['database']
            user = MOSAIC_DB['user']
            passwd = MOSAIC_DB['passwd']
            schema = 'imagemosaic'
            i = Introspect(database=dbname, host=host, port=port, user=user, password=passwd)
            i.delete_mosaic(layer.datastore.name, schema)
            i.close()

        if not 'no_thumbnail.jpg' in layer.thumbnail.name:
            if os.path.isfile(layer.thumbnail.path):
                os.remove(layer.thumbnail.path)
        
        # Limpiar triggers de conexión asociados a la capa
        _cleanup_layer_triggers(layer)
        
        # Limpiar triggers topológicos de la capa
        _cleanup_layer_topology_triggers(layer)
        
        Layer.objects.filter(pk=layer_id).delete()
        gs.deleteLayerRules(layer)
        core_utils.toc_remove_layer(layer)
        gs.createOrUpdateGeoserverLayerGroup(layer.layer_group)
        gs.reload_nodes()
    except Exception as e:
        logger.exception("error deleting layer")
        data = {
                'status': 'ERROR',
                'status_code': 400,
                'message': str(e),
            }
        return JsonResponse(data, status=400)


@login_required()
@staff_required
@require_http_methods(["GET", "HEAD"])
def layer_delete_table_info(request, layer_id):
    """
    Para el diálogo de borrar capa: si se puede mover también su tabla a la papelera.
    available=False oculta la opción; reason explica por qué no se puede (si procede).
    """
    layer = Layer.objects.filter(pk=layer_id).select_related('datastore').first()
    if layer is None:
        return JsonResponse({'available': False}, status=404)
    if not utils.can_manage_layer(request, layer):
        return JsonResponse({'available': False}, status=403)
    datastore = layer.datastore
    if layer.external or datastore is None or datastore.type != 'v_PostGIS':
        return JsonResponse({'available': False})
    table = layer.source_name or layer.name
    data = {'available': True, 'enabled': False, 'name': table,
            'table': '%s.%s' % (datastore.get_schema_name(), table)}
    if not db_trash.is_gvsigol_datastore(datastore):
        data['reason'] = _('The table is in an external database or in the public schema: it cannot be removed from gvSIG Online.')
    elif db_trash.layers_using(datastore, table).exclude(pk=layer.pk).exists():
        data['reason'] = _('Other layers use the same table.')
    else:
        try:
            i, _params = datastore.get_db_connection()
            with i as conn:
                deps = db_trash._dependents(conn.cursor, datastore.get_schema_name(), table)
            if deps:
                data['reason'] = _('Other database objects depend on the table: {deps}.').format(deps=', '.join(deps))
            else:
                data['enabled'] = True
        except Exception:
            logger.exception('Error checking the table of layer %s', layer_id)
            data['reason'] = _('The database could not be checked.')
    return JsonResponse(data)


def _get_managed_datastore(request, datastore_id):
    """Almacén cuyos recursos sin publicar y papelera puede gestionar el usuario (solo superusuario)."""
    if not db_trash.can_manage_trash(request.user):
        return None
    return Datastore.objects.filter(pk=datastore_id).select_related('workspace').first()


@login_required()
@staff_required
@require_http_methods(["GET", "HEAD"])
def datastore_resources(request, datastore_id):
    """
    Recursos sin publicar del almacén (los que se ofrecen al publicar una capa) y su
    papelera: se pueden mandar a la papelera, restaurar o eliminar definitivamente.
    """
    datastore = _get_managed_datastore(request, datastore_id)
    if datastore is None:
        return forbidden_view(request)
    managed = db_trash.is_gvsigol_datastore(datastore)
    resources = None
    resources_error = None
    if managed:
        try:
            resources = db_trash.unpublished_resources(datastore)
        except Exception:
            logger.exception('Error listing the unpublished resources of datastore %s', datastore_id)
        if resources is None:
            resources_error = _('The resources of the datastore could not be read from GeoServer.')
    # Publicados (filtro «Mostrar también las publicadas»): se ven, pero no se pueden borrar
    # (también las de otros almacenes que apuntan al mismo esquema)
    published = {}
    siblings = db_trash.same_schema_datastores(datastore) if managed else [datastore.pk]
    if managed:
        for layer in Layer.objects.filter(datastore__in=siblings, external=False).select_related(
                'datastore').order_by('title'):
            entry = published.setdefault(layer.source_name or layer.name, {'layers': [], 'sqlview': False})
            entry['layers'].append({'id': layer.id, 'title': layer.title or layer.name,
                                    'datastore': layer.datastore.name if layer.datastore_id != datastore.pk else None})
        for name in SqlView.objects.filter(datastore__in=siblings).values_list('name', flat=True):
            published.setdefault(name, {'layers': [], 'sqlview': False})['sqlview'] = True
    # Tipo, filas aproximadas y tamaño, para decidir qué se borra
    stats = db_trash.resource_stats(datastore, datastore.get_schema_name(),
                                    list(resources or []) + list(published)) if managed else {}
    resource_rows = [dict(name=name, **stats.get(name, {})) for name in (resources or [])]
    published_rows = [dict(name=name, published=True, layers=info['layers'], sqlview=info['sqlview'],
                           **stats.get(name, {})) for name, info in sorted(published.items())]
    # La papelera es del esquema: también lo que se movió desde otro almacén del mismo esquema
    trashed = list(TrashedResource.objects.filter(datastore__in=siblings).select_related('datastore'))
    other_datastores = sorted({ds.name for ds in Datastore.objects.filter(pk__in=siblings).exclude(pk=datastore.pk)})
    trash_stats = db_trash.resource_stats(datastore, db_trash.TRASH_SCHEMA, [t.trash_name for t in trashed])
    now = timezone.now()
    for t in trashed:
        t.expires_at = db_trash.expires_at(t)
        # Por fechas de calendario: lo movido hoy muestra los 30 días, no 29
        t.days_left = max(0, (timezone.localtime(t.expires_at).date() - timezone.localtime(now).date()).days)
        t.stats = trash_stats.get(t.trash_name, {})
    return render(request, 'datastore_resources.html', {
        'datastore': datastore,
        'managed': managed,
        'resources': resource_rows,
        'published': published_rows,
        'resources_error': resources_error,
        'trashed': trashed,
        'trash_schema': db_trash.TRASH_SCHEMA,
        'other_datastores': other_datastores,
        'retention_days': db_trash.retention_days(),
        # Fecha en la que se eliminaría lo que se mande hoy a la papelera
        'new_expiry': now + timedelta(days=db_trash.retention_days()),
    })


@login_required()
@staff_required
@require_http_methods(["POST"])
def datastore_resources_trash(request, datastore_id):
    """Manda a la papelera los recursos sin publicar indicados (names). Resultado por recurso."""
    datastore = _get_managed_datastore(request, datastore_id)
    if datastore is None:
        return JsonResponse({'message': _('You are not allowed to remove resources from this datastore.')}, status=403)
    names = request.POST.getlist('names')
    if not names:
        return JsonResponse({'message': _('No resource was given.')}, status=400)
    try:
        unpublished = db_trash.unpublished_resources(datastore)
    except Exception:
        logger.exception('Error listing the unpublished resources of datastore %s', datastore_id)
        unpublished = None
    if unpublished is None:
        return JsonResponse({'message': _('The resources of the datastore could not be read from GeoServer.')}, status=502)
    results = []
    for name in names:
        try:
            if name not in unpublished:
                raise db_trash.TrashError(_('"{name}" is not an unpublished resource of this datastore.').format(name=name))
            db_trash.trash_resource(datastore, name, request.user)
            results.append({'name': name, 'ok': True})
        except db_trash.TrashError as e:
            results.append({'name': name, 'ok': False, 'message': str(e)})
    return JsonResponse({'results': results})


def _trashed_operation(request, trashed_id, operation):
    record = TrashedResource.objects.filter(pk=trashed_id).select_related('datastore').first()
    if record is None:
        return JsonResponse({'message': _('The resource is no longer in the trash.')}, status=404)
    if not db_trash.can_manage_trash(request.user):
        return JsonResponse({'message': _('You are not allowed to manage the trash of this datastore.')}, status=403)
    try:
        operation(record, request.user)
    except db_trash.TrashError as e:
        return JsonResponse({'message': str(e)}, status=409)
    return JsonResponse({'ok': True})


@login_required()
@staff_required
@require_http_methods(["POST"])
def trashed_resource_restore(request, trashed_id):
    return _trashed_operation(request, trashed_id, db_trash.restore)


@login_required()
@staff_required
@require_http_methods(["POST"])
def trashed_resource_purge(request, trashed_id):
    return _trashed_operation(request, trashed_id, db_trash.purge)



@login_required()
@staff_required
def backend_datastore_list(request):
    """
    Lists the resources existing on a data store, retrieving the information
    directly from the backend (which may differ from resources available on
    Django DB). Useful to register new resources on Django DB.
    """
    if 'id_workspace' in request.GET:
        id_ws = request.GET['id_workspace']
        ws = Workspace.objects.get(id=id_ws)
        gs = geographic_servers.get_instance().get_server_by_id(ws.server.id)
        if ws:
            datastores = gs.getDataStores(ws)
            datastores_sorted = sorted(datastores)
            return HttpResponse(json.dumps(datastores_sorted))
    return HttpResponseBadRequest()


def _resource_list_error_response(datastore):
    """
    Respuesta cuando GeoServer no puede enumerar los recursos del almacén.
    En WMS en cascada suele deberse a una URL de capabilities incorrecta o
    inalcanzable: GeoServer responde 500 y, si no se captura, el listado
    acaba en un 500 opaco.
    """
    if getattr(datastore, 'type', None) == 'e_WMS':
        message = _("The WMS capabilities could not be read. Check that the capabilities URL is correct and that the remote service is available.")
    else:
        message = _("Service is unavailable")
    return JsonResponse({'message': message}, status=502)


def _backend_resource_list_response(datastore, list_type):
    gs = geographic_servers.get_instance().get_server_by_id(datastore.workspace.server.id)
    try:
        resources = gs.getResources(datastore.workspace, datastore, list_type)
        if resources is None:
            return _resource_list_error_response(datastore)
        return HttpResponse(json.dumps(sorted(resources)))
    except Exception:
        logger.exception("Error getting resources for datastore %s", datastore.id)
        return _resource_list_error_response(datastore)


@login_required()
@staff_required
def backend_resource_list_available(request):
    """
    Lists the resources existing on a data store, retrieving the information
    directly from the backend (which may differ from resurces available on
    Django DB). Useful to register new resources on Django DB.
    """
    if 'id_datastore' in request.GET:
        id_ds = request.GET['id_datastore']
        ds = Datastore.objects.get(id=id_ds)
        if not utils.can_use_datastore(request.user, ds):
            return HttpResponseForbidden(json.dumps([]))
        if ds:
            return _backend_resource_list_response(ds, 'available')
    return HttpResponseBadRequest()

@login_required()
@staff_required
def backend_resource_is_view(request):
    """Indica si un recurso de un datastore PostGIS es una vista SQL (para bloquear la calculadora)."""
    id_ds = request.GET.get('id_datastore')
    name = request.GET.get('name')
    if not id_ds or not name:
        return HttpResponseBadRequest()
    ds = Datastore.objects.filter(id=id_ds).first()
    if not ds or not utils.can_use_datastore(request.user, ds):
        return HttpResponseForbidden()
    is_view = False
    if ds.type == 'v_PostGIS':
        try:
            params = json.loads(ds.connection_params)
            schema = params.get('schema', 'public')
            i = Introspect(database=params['database'], host=params['host'], port=params['port'],
                           user=params['user'], password=params['passwd'])
            with i as c:
                is_view = bool(c.is_view(schema, name))
        except Exception as e:
            logger.warning("No se pudo comprobar si %s es vista: %s", name, e)
    return JsonResponse({'is_view': is_view})

@login_required()
@staff_required
def layergroup_list_editable(request):
    """
    Lists the layer groups editable by the current user
    """
    if 'id_datastore' in request.GET:
        id_ds = request.GET['id_datastore']
        layergroup_id = request.GET.get('layergroup_id')
        ds = Datastore.objects.get(id=id_ds)
        if not utils.can_use_datastore(request, ds):
            return HttpResponseForbidden("[]")
        if ds:
            layer_groups = []
            if layergroup_id:
                lg_list = utils.get_user_layergroups(request).filter(id=layergroup_id)
            else:
                lg_list = utils.get_user_layergroups(request, permissions=LayerGroupRole.PERM_INCLUDEINPROJECTS) | LayerGroup.objects.filter(name='__default__')
            lg_list = lg_list.filter(server_id=ds.workspace.server.id).order_by('name').distinct()
            for lg in lg_list:
                layer_group = {
                    'value': lg.id,
                    'text': lg.name
                }
                layer_groups.append(layer_group)
            return JsonResponse(layer_groups, safe=False)

    return HttpResponseBadRequest()

@login_required()
@staff_required
def backend_resource_list_configurable(request):
    """
    Lists the resources existing on a data store, retrieving the information
    directly from the backend (which may differ from resurces available on
    Django DB). Useful to register new resources on Django DB.
    """
    if 'id_datastore' in request.GET:
        id_ds = request.GET['id_datastore']
        ds = Datastore.objects.get(id=id_ds)
        if not utils.can_use_datastore(request.user, ds):
            return HttpResponseForbidden("[]")
        if ds:
            return _backend_resource_list_response(ds, 'configurable')
    return HttpResponseBadRequest()


@login_required()
@staff_required
def backend_resource_list(request):
    """
    Lists the resources existing on a data store, retrieving the information
    directly from the backend (which may differ from resurces available on
    Django DB). Useful to register new resources on Django DB.
    """
    if 'id_datastore' in request.GET:
        type = 'all'
        if 'type' in request.GET:
            type = request.GET['type']
        id_ds = request.GET['id_datastore']
        ds = Datastore.objects.get(id=id_ds)
        if not utils.can_use_datastore(request.user, ds):
            return HttpResponseForbidden("[]")
        if ds:
            return _backend_resource_list_response(ds, type)
    return HttpResponseBadRequest()


@login_required()
@staff_required
def backend_fields_list(request):
    """
    Lists the resources existing on a data store, retrieving the information
    directly from the backend (which may differ from resources available on
    Django DB). Useful to register new resources on Django DB.
    """

    if 'name_datastore' in request.GET and 'id_workspace' in request.GET and 'name_resource' in request.GET:
        name = request.GET['name_resource']
        ds_name = request.GET['name_datastore']
        id_ws = request.GET['id_workspace']
        ws = Workspace.objects.get(id=id_ws)
        ds = Datastore.objects.get(name=ds_name, workspace=ws)
    elif 'datastore_id' in request.GET and 'table_name' in request.GET:
        datastore_id = request.GET['datastore_id']
        name = request.GET['table_name']
        ds = Datastore.objects.get(id=datastore_id)
    if ds:
        if not utils.can_use_datastore(request.user, ds):
            return HttpResponseForbidden("[]")
        layer = Layer.objects.filter(external=False).filter(datastore=ds, name=name).first()
        params = json.loads(ds.connection_params)
        host = params['host']
        port = params['port']
        dbname = params['database']
        user = params['user']
        passwd = params['passwd']
        schema = params.get('schema', 'public')
        i = Introspect(database=dbname, host=host, port=port, user=user, password=passwd)
        layer_defs = i.get_fields_info(name, schema)
        geom_cols = set(i.get_geometry_columns(name, schema) or [])
        pk_cols = set(i.get_pk_columns(name, schema) or [])
        i.close()
        result_resources = []
        conf = None
        if layer and layer.conf:
            conf = ast.literal_eval(layer.conf)
        for resource_def in layer_defs:
            resource = resource_def['name']
            field = {
                'name': resource,
                'type': resource_def.get('type'),
                'is_geometry': resource in geom_cols,
                'is_pk': resource in pk_cols,
            }
            if conf:
                founded = False
                for f in conf['fields']:
                    if f['name'] == resource:
                        field['name'] = f['name']
                        for id, language in LANGUAGES:
                            field['title-'+id] = utils.get_field_title_for_lang(
                                f, id, field['name'])
                        result_resources.append(field)
                        founded = True
                        break
                if not founded:
                    for id, language in LANGUAGES:
                        field['title-'+id] = resource
                    result_resources.append(field)
            else:
                for id, language in LANGUAGES:
                    field['title-'+id] = resource
                result_resources.append(field)

        result_resources_sorted = sorted(result_resources, key=lambda rk: rk.get('name', ''))
        return HttpResponse(json.dumps(result_resources_sorted))

    return HttpResponseBadRequest()


def do_add_layer(server, datastore, name, title, is_queryable, extraParams):
    workspace = datastore.workspace

    # first create the resource on the backend
    server.createResource(
        workspace,
        datastore,
        name,
        title,
        extraParams=extraParams
    )

    if datastore.type != 'e_WMS' and datastore.type != 'c_ImageMosaic':
        server.setQueryable(
            workspace.name,
            datastore.name,
            datastore.type,
            name,
            is_queryable
        )

def do_config_layer(server, layer, featuretype):
    layer_autoconfig(layer, featuretype)
    layer.save()
    ds_type = layer.datastore.type
    if ds_type == 'c_ImageMosaic':
        server.updateImageMosaicTemporal(layer.datastore, layer)
    elif ds_type[0:2] == 'v_':
        utils.set_time_enabled(server, layer)
    if ds_type != 'e_WMS':
        create_symbology(server, layer)
        server.updateThumbnail(layer, 'create')

    core_utils.toc_add_layer(layer)
    server.createOrUpdateGeoserverLayerGroup(layer.layer_group)
    server.reload_nodes()

def create_symbology(server, layer):
    style_name = layer.datastore.workspace.name + '_' + layer.name + '_1'
    server.createDefaultStyle(layer, style_name)
    server.setLayerStyle(layer, style_name, True)
    layer.save()



# «Actualizar capa cada...»: el formulario trabaja en segundos y en la BD se guardan milisegundos, que es
# lo que leen los visores (SPA y clásico), con el mismo mínimo de 30 s que aplican ellos
REAL_TIME_MIN_SECONDS = 30
REAL_TIME_DEFAULT_SECONDS = 60


def _update_interval_ms_from_form(value):
    try:
        seconds = int(round(float(str(value).strip().replace(',', '.'))))
    except (TypeError, ValueError, OverflowError):
        seconds = REAL_TIME_DEFAULT_SECONDS
    return max(seconds, REAL_TIME_MIN_SECONDS) * 1000


@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def layer_add(request):
    return layer_add_with_group(request, None)

def _get_default_abstract(layer_type, title):
    return utils.default_layer_abstract(layer_type, title)


@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def layer_add_with_group(request, layergroup_id):
    redirect_to_layergroup = request.GET.get('redirect')
    from_redirect = request.GET.get('from_redirect')
    project_id = request.GET.get('project_id')
    test_rollback = request.GET.get('test_rollback') or request.POST.get('test_rollback')
    logger.debug(f"DEBUG test_rollback: GET={request.GET.get('test_rollback')}, POST={request.POST.get('test_rollback')}, final={test_rollback}")

    if redirect_to_layergroup:
        if from_redirect:
            query_string = '?redirect=' + from_redirect
        else:
            query_string = ''
        if project_id:
            back_url =  reverse('layergroup_update_with_project', kwargs={'lgid': layergroup_id, 'project_id': project_id})+query_string
        else:
            back_url = reverse('layergroup_update', kwargs={'lgid': layergroup_id})+query_string
    else:
        back_url = reverse('layer_list')

    roles = []
    if request.method == 'POST':
        form = LayerForm(request.POST)
        is_visible = False
        if 'visible' in request.POST:
            is_visible = True

        is_queryable = False
        if 'queryable' in request.POST:
            is_queryable = True

        cached = False
        if 'cached' in request.POST:
            cached = True

        single_image = False
        if 'single_image' in request.POST:
            single_image = True
            cached = False

        allow_download = False
        if 'allow_download' in request.POST:
            allow_download = True

        allow_calculated_fields = False
        if 'allow_calculated_fields' in request.POST:
            allow_calculated_fields = True

        real_time = False
        if 'real_time' in request.POST:
            real_time = True

        # Procesar el formato seleccionado
        format_value = request.POST.get('format', 'image/png')
        vector_tile = False
        if format_value == 'vector-tiles':
            vector_tile = True
            # Si es vector tiles, guardar image/png como formato por defecto
            format_value = 'image/png'

        is_public = (request.POST.get('resource-is-public') is not None)

        try:
            maxFeatures = int(request.POST.get('max_features', 0))
        except:
            maxFeatures = 0

        # Información detallada: HTML limpio si trae algo peligroso; ficha guiada si se envía
        (detailed_info_enabled, detailed_info_button_title, detailed_info_html,
         detailed_info_data) = detailed_info_utils.from_post(request.POST)

        time_enabled = False
        time_field=''
        time_endfield=''
        time_presentation = ''
        time_resolution_year = 0
        time_resolution_month = 0
        time_resolution_week = 0
        time_resolution_day = 0
        time_resolution_hour = 0
        time_resolution_minute = 0
        time_resolution_second = 0
        time_default_value_mode = ''
        time_default_value = ''

        time_resolution = ''

        if 'time_enabled' in request.POST:
            time_enabled = True
            time_field = request.POST.get('time_enabled_field')
            time_endfield = request.POST.get('time_enabled_endfield')
            time_presentation = request.POST.get('time_presentation')
            time_default_value_mode = request.POST.get('time_default_value_mode')
            time_default_value = request.POST.get('time_default_value')

            time_resolution = request.POST.get('time_resolution')

        if form.is_valid():
            try:
                datastore = form.cleaned_data['datastore']
                layergroup = form.cleaned_data['layer_group']
                if datastore.type == 'v_PostGIS' and time_enabled:
                    terr = utils.validate_temporal_layer_post_params(
                        time_enabled, time_field, time_presentation,
                        time_default_value_mode, time_default_value)
                    if terr:
                        form.add_error(None, terr)
                        raise utils.TemporalValidationFailed()
                if not utils.can_use_datastore(request, datastore):
                    raise ValueError(_("You are not allowed to use the selected datastore"))
                if not utils.can_use_layergroup(request, layergroup, permission=LayerGroupRole.PERM_INCLUDEINPROJECTS):
                    raise ValueError(_("You are not allowed to manage the selected layergroup"))
                workspace = datastore.workspace
                extraParams = {}
                has_geometry = True
                
                abstract = request.POST.get('md-abstract')
                fields_info = None  # Para almacenar información detallada de campos

                assigned_read_roles = []
                assigned_write_roles = []
                assigned_manage_roles = []
                for key in request.POST:
                    if 'read-usergroup-' in key:
                        assigned_read_roles.append(key[len('read-usergroup-'):])
                    elif 'manage-usergroup-' in key:
                        assigned_manage_roles.append(key[len('manage-usergroup-'):])

                if datastore.type == 'v_PostGIS':
                    extraParams['maxFeatures'] = maxFeatures
                    dts = datastore
                    params = json.loads(dts.connection_params)
                    host = params['host']
                    port = params['port']
                    dbname = params['database']
                    user = params['user']
                    passwd = params['passwd']
                    schema = params.get('schema', 'public')
                    i = Introspect(database=dbname, host=host, port=port, user=user, password=passwd)
                    with i as c:
                        fields = c.get_fields(form.cleaned_data['name'], schema)
                        is_view = c.is_view(schema, form.cleaned_data['name'])
                        has_geometry = bool(c.get_geometry_columns(form.cleaned_data['name'], schema))
                        # Obtener información detallada de campos para el abstract
                        if not abstract:
                            try:
                                fields_info = c.get_fields_info(form.cleaned_data['name'], schema)
                            except Exception as e:
                                logging.getLogger(__name__).warning(f"No se pudo obtener fields_info: {str(e)}")
                                fields_info = None

                    if not is_view:
                        for key in request.POST:
                            if 'write-usergroup-' in key:
                                assigned_write_roles.append(key[len('write-usergroup-'):])
                else:
                    is_view = False
                roles = utils.get_layer_checked_roles_from_user_input(assigned_read_roles, assigned_write_roles, assigned_manage_roles)
                if datastore.type == 'v_PostGIS':
                    for field in fields:
                        if ' ' in field:
                            raise ValueError(_("Invalid layer fields: '{value}'. Layer can't have fields with whitespaces").format(value=field))

                server = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
                # first create the resource on the backend
                do_add_layer(server, datastore, form.cleaned_data['name'], form.cleaned_data['title'], is_queryable, extraParams)
                
                newRecord = None
                layer_id = None
                try:
                    # Generar abstract estructurado si no existe
                    if not abstract:
                        abstract = _get_default_abstract(datastore.type, form.cleaned_data['title'])

                    # save it on DB if successfully created
                    del form.cleaned_data['format']
                    newRecord = Layer(**form.cleaned_data)
                    if not newRecord.source_name:
                        newRecord.source_name = newRecord.name
                    newRecord.external = False
                    newRecord.created_by = request.user.username
                    newRecord.type = datastore.type
                    newRecord.visible = is_visible
                    newRecord.queryable = is_queryable
                    newRecord.allow_download = allow_download
                    # Una vista SQL no admite ALTER/UPDATE: la calculadora no puede escribir en ella
                    newRecord.allow_calculated_fields = allow_calculated_fields if (datastore.type == 'v_PostGIS' and not is_view) else False
                    newRecord.cached = cached
                    newRecord.single_image = single_image
                    newRecord.abstract = abstract
                    newRecord.time_enabled = time_enabled
                    newRecord.time_enabled_field = time_field
                    newRecord.time_enabled_endfield = time_endfield
                    newRecord.time_presentation = time_presentation
                    newRecord.time_resolution_year = time_resolution_year
                    newRecord.time_resolution_month = time_resolution_month
                    newRecord.time_resolution_week = time_resolution_week
                    newRecord.time_resolution_day = time_resolution_day
                    newRecord.time_resolution_hour = time_resolution_hour
                    newRecord.time_resolution_minute = time_resolution_minute
                    newRecord.time_resolution_second = time_resolution_second
                    newRecord.time_default_value_mode = time_default_value_mode
                    newRecord.time_default_value = time_default_value
                    newRecord.time_resolution = time_resolution
                    newRecord.detailed_info_enabled = detailed_info_enabled
                    newRecord.detailed_info_button_title = detailed_info_button_title
                    newRecord.detailed_info_html = detailed_info_html
                    newRecord.timeout = request.POST.get('timeout')
                    newRecord.real_time = real_time
                    newRecord.vector_tile = vector_tile
                    newRecord.update_interval = _update_interval_ms_from_form(request.POST.get('update_interval'))

                    params = {}
                    params['format'] = format_value
                    params['has_geometry'] = has_geometry
                    newRecord.external_params = json.dumps(params)

                    newRecord.save()
                    layer_id = newRecord.id
                    detailed_info_utils.save_data(newRecord, detailed_info_data)

                    # EXCEPCIÓN ARTIFICIAL PARA PROBAR ROLLBACK
                    if test_rollback == '1':
                        raise Exception("TEST_ROLLBACK_1: Excepción artificial después de guardar en BD")

                    featuretype = {
                        'max_features': maxFeatures
                    }

                    utils.set_layer_permissions(newRecord, is_public, assigned_read_roles, assigned_write_roles, assigned_manage_roles)

                    if test_rollback == '2':
                        raise Exception("TEST_ROLLBACK_2: Excepción artificial después de configurar permisos")

                    do_config_layer(server, newRecord, featuretype)

                    if test_rollback == '3':
                        raise Exception("TEST_ROLLBACK_3: Excepción artificial después de configurar la capa")

                    if not download_clip.save_layer_clip_config(newRecord, request.POST, allow_download, is_public):
                        messages.warning(request, _('Only Polygon / MultiPolygon layers can be used as quick filters.'))

                    if newRecord.cached:
                        tasks.update_wmts_layer_info.apply_async(args=[newRecord.id])

                    if redirect_to_layergroup and (layergroup_id != newRecord.layer_group.id):
                        new_layergroup_id = newRecord.layer_group.id
                        if project_id:
                            to_url =  reverse('layergroup_update_with_project', kwargs={'lgid': new_layergroup_id, 'project_id': project_id})+query_string
                        else:
                            to_url = reverse('layergroup_update', kwargs={'lgid': new_layergroup_id})+query_string
                    else:
                        to_url = back_url
                    return HttpResponseRedirect(to_url)
                    
                except Exception as layer_error:
                    # ROLLBACK: Si falló en cualquier punto después de crear el recurso en el backend, eliminarlo
                    layer_name = form.cleaned_data.get('name', 'unknown')
                    logger.error(f"Error during layer creation/configuration for layer '{layer_name}' (ID: {layer_id}). Initiating rollback: {str(layer_error)}")
                    rollback_failed = False
                    rollback_error_msg = None
                    layer_deleted_successfully = False
                    
                    try:
                        # 1. Eliminar estilos primero
                        if newRecord is not None and layer_id is not None:
                            try:
                                server.deleteLayerStyles(newRecord)
                                logger.info(f"Styles deleted during rollback for layer '{layer_name}'")
                            except Exception as style_error:
                                logger.warning(f"Could not delete styles during rollback for layer '{layer_name}': {str(style_error)}")
                        
                        # 2. Eliminar el recurso de GeoServer (purge=False para preservar la vista/tabla de BD)
                        # Nota: deleteResource puede fallar si el recurso está referenciado por un LayerGroup,
                        # pero esto se maneja más abajo eliminando la capa primero
                        try:
                            if newRecord is None:
                                temp_layer = Layer(
                                    name=form.cleaned_data['name'],
                                    datastore=datastore,
                                    layer_group=layergroup
                                )
                                logger.debug(f"Deleting resource '{layer_name}' from backend (temp_layer, purge=False)")
                                server.deleteResource(workspace, datastore, temp_layer, purge=False)
                            else:
                                logger.debug(f"Deleting resource '{layer_name}' from backend (newRecord, purge=False)")
                                server.deleteResource(workspace, datastore, newRecord, purge=False)
                            
                            # Verificar que el recurso realmente se eliminó pq deleteResource siempre retorna true
                            try:
                                import time
                                time.sleep(0.5)  # Pequeña espera para que GeoServer procese la eliminación
                                catalog = server.getGsconfig()
                                deleted_resource = catalog.get_resource(layer_name, datastore.name, workspace.name)
                                if deleted_resource is None:
                                    logger.info(f"Layer '{layer_name}' resource successfully deleted from backend during rollback (purge=False to preserve database view/table)")
                                    layer_deleted_successfully = True
                                else:
                                    logger.warning(f"Resource '{layer_name}' still exists in GeoServer after deletion attempt during rollback")
                                    # Si el recurso sigue existiendo, puede ser que esté referenciado por un LayerGroup
                                    # Intentar eliminar la capa asociada primero
                                    try:
                                        # Nombre cualificado: puede haber capas homónimas en otros workspaces
                                        layer_to_delete = catalog.get_layer(workspace.name + ':' + layer_name)
                                        if layer_to_delete:
                                            try:
                                                catalog.delete(layer_to_delete, purge=False, recurse=True)
                                                logger.warning(f"Successfully deleted layer '{layer_to_delete.name}' during rollback")
                                                layer_deleted_successfully = True
                                                time.sleep(0.5)

                                                deleted_resource_check = catalog.get_resource(layer_name, datastore.name, workspace.name)
                                                if deleted_resource_check is None:
                                                    logger.info(f"Resource '{layer_name}' successfully deleted after removing layer during rollback")
                                                else:
                                                    logger.warning(f"Resource '{layer_name}' still exists after deleting layer during rollback (will be cleaned up automatically later)")
                                            except Exception as layer_delete_error:
                                                error_msg = str(layer_delete_error)
                                                logger.warning(f"Could not delete layer '{layer_to_delete.name}' during rollback: {error_msg}")
                                    except Exception as layer_search_error:
                                        logger.warning(f"Could not search for layer during rollback: {str(layer_search_error)}")
                            except Exception as verify_error:
                                logger.debug(f"Could not verify resource deletion (this may be normal): {str(verify_error)}")
                                
                        except Exception as backend_error:
                            logger.exception(f"Error deleting resource from backend during rollback for layer '{layer_name}': {str(backend_error)}")
                            rollback_failed = True
                            rollback_error_msg = f"Backend cleanup failed: {str(backend_error)}"
                        
                        # 3. Recargar el datastore para que el recurso aparezca como disponible de nuevo después del rollback
                        try:
                            server.rest_catalog.datastore_reload(workspace.name, datastore.name, user=server.user, password=server.password)
                            logger.info(f"Datastore '{datastore.name}' reloaded during rollback for layer '{layer_name}' to refresh available resources list")
                            # Esperar un poco más después de recargar el datastore
                            import time
                            time.sleep(2)
                        except Exception as datastore_reload_error:
                            logger.warning(f"Could not reload datastore during rollback for layer '{layer_name}': {str(datastore_reload_error)}")
                        
                        # 4. Eliminar de TOC
                        if newRecord is not None and layer_id is not None:
                            try:
                                core_utils.toc_remove_layer(newRecord)
                                logger.info(f"Layer removed from TOC during rollback for layer '{layer_name}'")
                            except Exception as toc_error:
                                logger.warning(f"Could not remove layer from TOC during rollback for layer '{layer_name}': {str(toc_error)}")
                        
                        # 5. Eliminar thumbnail
                        if newRecord is not None and hasattr(newRecord, 'thumbnail') and newRecord.thumbnail:
                            try:
                                if not 'no_thumbnail.jpg' in newRecord.thumbnail.name:
                                    if os.path.isfile(newRecord.thumbnail.path):
                                        os.remove(newRecord.thumbnail.path)
                                        logger.info(f"Thumbnail deleted during rollback for layer '{layer_name}'")
                            except Exception as thumb_error:
                                logger.warning(f"Could not delete thumbnail during rollback for layer '{layer_name}': {str(thumb_error)}")
                        
                        # 6. Eliminar de la BD
                        if layer_id is not None:
                            try:
                                Layer.objects.filter(pk=layer_id).delete()
                                logger.info(f"Layer {layer_id} deleted from database during rollback")
                            except Exception as db_error:
                                logger.exception(f"Error deleting layer {layer_id} from database during rollback: {str(db_error)}")
                                rollback_failed = True
                                if rollback_error_msg:
                                    rollback_error_msg += f"; Database cleanup failed: {str(db_error)}"
                                else:
                                    rollback_error_msg = f"Database cleanup failed: {str(db_error)}"

                        # 7. Reglas de acceso: solo si la capa ya no existe en GeoServer. Si siguiera publicada,
                        # borrarlas la dejaría accesible públicamente.
                        if layer_deleted_successfully:
                            if layer_id is not None:
                                try:
                                    server.deleteLayerRules(newRecord)
                                    logger.info(f"Access rules deleted during rollback for layer '{layer_name}'")
                                except Exception as rules_error:
                                    logger.warning(f"Could not delete access rules during rollback for layer '{layer_name}': {str(rules_error)}")
                        else:
                            rollback_failed = True
                            not_deleted_msg = f"Layer '{workspace.name}:{layer_name}' could not be confirmed as deleted from the backend"
                            rollback_error_msg = f"{rollback_error_msg}; {not_deleted_msg}" if rollback_error_msg else not_deleted_msg

                        # 8. Actualizar LayerGroup SOLO si la capa NO se eliminó exitosamente. Si se eliminó, LayerGroup se actualizó automáticamente.
                        if not layer_deleted_successfully:
                            if newRecord is not None and layer_id is not None:
                                try:
                                    server.createOrUpdateGeoserverLayerGroup(newRecord.layer_group)
                                    logger.info(f"LayerGroup refreshed in backend during rollback for layer '{layer_name}' (after resource deletion)")
                                except Exception as layergroup_error:
                                    logger.warning(f"Could not refresh LayerGroup during rollback for layer '{layer_name}': {str(layergroup_error)}")
                            elif layergroup is not None:
                                try:
                                    server.createOrUpdateGeoserverLayerGroup(layergroup)
                                    logger.info(f"LayerGroup refreshed in backend during rollback for layer '{layer_name}' (after resource deletion, using form layergroup)")
                                except Exception as layergroup_error:
                                    logger.warning(f"Could not refresh LayerGroup during rollback for layer '{layer_name}': {str(layergroup_error)}")
                        else:
                            logger.debug(f"LayerGroup update skipped during rollback for layer '{layer_name}' (layer was deleted successfully, LayerGroup already updated)")
                    except Exception as cleanup_error:
                        logger.exception(f"Error during cleanup rollback for layer '{layer_name}': {str(cleanup_error)}")
                        rollback_failed = True
                        rollback_error_msg = f"Critical cleanup error: {str(cleanup_error)}"
                    
                    if rollback_failed and rollback_error_msg:
                        setattr(layer_error, 'rollback_failed', True)
                        setattr(layer_error, 'rollback_error', rollback_error_msg)
                        logger.error(f"ROLLBACK FAILED for layer '{layer_name}': {rollback_error_msg}")
                    
                    # Re-lanzar el error original para que se maneje en el except externo
                    raise
            except utils.TemporalValidationFailed:
                pass
            except rest_geoserver.RequestError as e:
                msg = e.server_message
                logger.exception(msg)
                
                if hasattr(e, 'rollback_failed') and e.rollback_failed:
                    rollback_msg = getattr(e, 'rollback_error', 'Unknown error')
                    msg += '. ' + _("WARNING: Rollback failed") + ': ' + rollback_msg
                    logger.critical(f"Layer publication failed AND rollback failed: {msg}")
                
                form.add_error(None, msg)
            except Exception as e:
                msg = _("Error: layer could not be published") + '. ' + str(e)
                logger.exception(msg)
                
                if hasattr(e, 'rollback_failed') and e.rollback_failed:
                    rollback_msg = getattr(e, 'rollback_error', 'Unknown error')
                    msg += '. ' + _("WARNING: Rollback failed") + ': ' + rollback_msg
                    logger.critical(f"Layer publication failed AND rollback failed: {msg}")
                
                # FIXME: the backend should raise more specific exceptions to identify the cause (e.g. layer exists, backend is offline)
                form.add_error(None, msg)

    else:
        form = LayerForm()
        if not request.user.is_superuser:
            # Usuario staff: sus propios datastores + los que tienen permiso por rol + allow_all + DefaultUserDatastore
            from gvsigol_services.models import DatastoreRole
            from gvsigol_auth import auth_backend
            user_roles = auth_backend.get_roles(request.user)
            permitted_ds_ids = DatastoreRole.objects.filter(
                role__in=user_roles,
                can_use=True
            ).values_list('datastore_id', flat=True)
            
            form.fields['datastore'].queryset = (
                Datastore.objects.filter(created_by=request.user.username) |
                Datastore.objects.filter(defaultuserdatastore__username=request.user.username) |
                Datastore.objects.filter(id__in=permitted_ds_ids) |
                Datastore.objects.filter(allow_all=True)
            ).order_by('name').distinct()
            form.fields['layer_group'].queryset = (utils.get_user_layergroups(request) | LayerGroup.objects.filter(name='__default__')).order_by('name').distinct()
        if layergroup_id:
            try:
                lyrgroup = LayerGroup.objects.get(id=layergroup_id)
                form.fields['datastore'].queryset = form.fields['datastore'].queryset.filter(workspace__server__id=lyrgroup.server_id)
                form.fields['layer_group'].queryset = form.fields['layer_group'].queryset.filter(id=layergroup_id)
            except LayerGroup.DoesNotExist:
                pass
        roles = utils.get_all_user_roles_checked_by_layer(None, get_primary_user_role(request))
        is_public = False

    datastore_types = {}
    for datastore in Datastore.objects.all():
        datastore_types[datastore.id] = datastore.type
    posted_detailed_info = request.method == 'POST'
    return render(request, 'layer_add.html', {
            'form': form,
            'detailed_info_form': detailed_info_utils.form_context(
                None, request.POST.get('detailed_info') if posted_detailed_info else None),
            'detailed_info_enabled': posted_detailed_info and request.POST.get('detailed_info_enabled') is not None,
            'detailed_info_button_title': request.POST.get('detailed_info_button_title') if posted_detailed_info else None,
            'detailed_info_html': request.POST.get('detailed_info_html') if posted_detailed_info else None,
            'clip': _posted_clip_context(request) if request.method == 'POST' else _layer_clip_context(),
            'datastore_types': json.dumps(datastore_types),
            'roles': roles,
            'resource_is_public': is_public,
            'redirect_to_layergroup': redirect_to_layergroup,
            'layergroup_id': layergroup_id,
            'from_redirect': from_redirect,
            'project_id': project_id,
            'back_url': back_url,
            'test_rollback': test_rollback
            })

@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def layer_update(request, layer_id):
    redirect_to_layergroup = request.GET.get('redirect')
    from_redirect = request.GET.get('from_redirect')
    project_id = request.GET.get('project_id')
    layergroup_id = request.GET.get('layergroup_id')
    try:
        layer = Layer.objects.get(id=int(layer_id))
        if not utils.can_manage_layer(request, layer):
            return forbidden_view(request)
    except Layer.DoesNotExist:
        return not_found_view(request)

    if request.method == 'POST':
        updatedParams = {}
        workspace = request.POST.get('workspace')
        datastore = request.POST.get('datastore')
        name = request.POST.get('name')
        title = request.POST.get('title')
        if 'md-abstract' in request.POST:
            abstract = request.POST.get('md-abstract')
        else:
            # Con el plugin de catálogo el formulario no lleva el resumen: se conserva el que hay
            abstract = layer.abstract
        if not abstract:
            abstract = _get_default_abstract(layer.type, title)

        updatedParams['title'] = title
        if not layergroup_id:
            layergroup_id = request.POST.get('layer_group', None)
        try:
            if layergroup_id:
                layer_group = LayerGroup.objects.get(id=layergroup_id)
            else:
                layer_group = layer.layer_group
        except LayerGroup.DoesNotExist:
            return not_found_view(request)
        if layer.layer_group != layer_group and not (utils.can_manage_layergroup(request, layer.layer_group)
                                                     and utils.can_manage_layergroup(request, layer_group)):
            # don't allow changing layer_group if the user can't manage the previous and the new layergroups
            return forbidden_view(request)
        layerConf = ast.literal_eval(layer.conf) if layer.conf else {}

        is_visible = False
        if 'visible' in request.POST:
            is_visible = True

        is_queryable = False
        if 'queryable' in request.POST:
            is_queryable = True

        cached = False
        if 'cached' in request.POST:
            cached = True

        single_image = False
        if 'single_image' in request.POST:
            single_image = True
            cached = False

        allow_download = False
        if 'allow_download' in request.POST:
            allow_download = True

        allow_calculated_fields = False
        if 'allow_calculated_fields' in request.POST:
            allow_calculated_fields = True

        real_time = False
        if 'real_time' in request.POST:
            real_time = True

        # Procesar el formato seleccionado
        format_value = request.POST.get('format', 'image/png')
        vector_tile = False
        if format_value == 'vector-tiles':
            vector_tile = True
            # Si es vector tiles, guardar image/png como formato por defecto
            format_value = 'image/png'

        assigned_read_roles = []
        assigned_manage_roles = []
        for key in request.POST:
            if 'read-usergroup-' in key:
                assigned_read_roles.append(key[len('read-usergroup-'):])
            elif 'manage-usergroup-' in key:
                assigned_manage_roles.append(key[len('manage-usergroup-'):])

        assigned_write_roles = []
        is_view = False
        if layer.type == 'v_PostGIS':
            try:
                dbi, src, schema = layer.get_db_connection()
                with dbi as c:
                    is_view = c.is_view(schema, src)
            except Exception as e:
                logger.warning(
                    "layer_update POST: no se pudo comprobar si la capa %s es vista: %s",
                    layer_id, e,
                )
                is_view = False
        if not is_view:
            for key in request.POST:
                if 'write-usergroup-' in key:
                    assigned_write_roles.append(key[len('write-usergroup-'):])

        is_public = (request.POST.get('resource-is-public') is not None)
        if layer.public and not is_public and 'gvsigol_plugin_panels' in settings.INSTALLED_APPS:
            from gvsigol_plugin_panels.models import Panel
            dependent_panels = Panel.objects.filter(is_public=True).filter(
                Q(widgets__layer=layer)
                | Q(datasets__layer=layer)
                | Q(widgets__dataset__layer=layer)
            ).distinct()
            if dependent_panels.exists():
                names = ', '.join(dependent_panels.values_list('title', flat=True))
                messages.error(
                    request,
                    _('This layer cannot be made private because it is used by public panels: {}').format(names),
                )
                return redirect(request.get_full_path())

        if layer.datastore.type.startswith('v_'):
            try:
                maxFeatures = int(request.POST.get('max_features', 0))
            except:
                maxFeatures = 0
            updatedParams['maxFeatures'] = maxFeatures
            layerConf['featuretype'] = layerConf.get('featuretype', {})
            layerConf['featuretype']['max_features'] = maxFeatures

        # Información detallada: HTML limpio si trae algo peligroso; ficha guiada si se envía
        (detailed_info_enabled, detailed_info_button_title, detailed_info_html,
         detailed_info_data) = detailed_info_utils.from_post(request.POST, layer)

        time_enabled = False
        time_field=''
        time_endfield=''
        time_presentation = ''
        time_resolution_year = 0
        time_resolution_month = 0
        time_resolution_week = 0
        time_resolution_day = 0
        time_resolution_hour = 0
        time_resolution_minute = 0
        time_resolution_second = 0
        time_default_value_mode = ''
        time_default_value = ''

        time_resolution = ''

        if 'time_enabled' in request.POST:
            time_enabled = True
            time_field = request.POST.get('time_enabled_field')
            time_endfield = request.POST.get('time_enabled_endfield')
            time_presentation = request.POST.get('time_presentation')
            try:
                time_resolution_year = int(request.POST.get('time_resolution_year'))
                time_resolution_month = int(request.POST.get('time_resolution_month'))
                time_resolution_week = int(request.POST.get('time_resolution_week'))
                time_resolution_day = int(request.POST.get('time_resolution_day'))
                time_resolution_hour = int(request.POST.get('time_resolution_hour'))
                time_resolution_minute = int(request.POST.get('time_resolution_minute'))
                time_resolution_second = int(request.POST.get('time_resolution_second'))
            except:
                logger.exception('Error getting time values')

            time_default_value_mode = request.POST.get('time_default_value_mode')
            time_default_value = request.POST.get('time_default_value')

            time_resolution = request.POST.get('time_resolution')

        layer_md_uuid = request.POST.get('uuid', '').strip()
        core_utils.update_layer_metadata_uuid(layer, layer_md_uuid)

        old_layer_group = LayerGroup.objects.get(id=layer.layer_group_id)

        ds = Datastore.objects.get(id=layer.datastore.id)
        gs = geographic_servers.get_instance().get_server_by_id(ds.workspace.server.id)
        if ds.type == 'v_PostGIS' and time_enabled:
            temporal_err = utils.validate_temporal_layer_post_params(
                time_enabled, time_field, time_presentation,
                time_default_value_mode, time_default_value)
            if temporal_err:
                form = LayerUpdateForm(request, request.POST, layergroup_id=layergroup_id, instance=layer)
                form.add_error(None, temporal_err)
                return render(request, 'layer_update.html', _layer_update_build_render_context(
                    request, layer, layer_id, layergroup_id, project_id, from_redirect, redirect_to_layergroup, form))
        if gs.updateResource(workspace, layer.datastore.name, layer.datastore.type, name, updatedParams=updatedParams):
            layer.title = title
            layer.cached = cached
            layer.visible = is_visible
            layer.abstract = abstract
            layer.queryable = is_queryable
            layer.allow_download = allow_download
            # Una vista SQL no admite ALTER/UPDATE: la calculadora no puede escribir en ella
            layer.allow_calculated_fields = (
                allow_calculated_fields and ds.type == 'v_PostGIS' and not _layer_source_is_view(layer)
            )
            layer.single_image = single_image
            # Solo al cambiar de grupo se coloca al final del nuevo; si no, conserva su posición
            group_changed = layer.layer_group_id != layer_group.id
            layer.layer_group = layer_group
            if group_changed:
                max_order = layer_group.layer_set.aggregate(Max('order')).get('order__max')
                layer.order = max_order + 1 if max_order is not None else layer.order
            layer.time_enabled = time_enabled
            layer.time_enabled_field = time_field
            layer.time_enabled_endfield = time_endfield
            layer.time_presentation = time_presentation
            layer.time_resolution_year = time_resolution_year
            layer.time_resolution_month = time_resolution_month
            layer.time_resolution_week = time_resolution_week
            layer.time_resolution_day = time_resolution_day
            layer.time_resolution_hour = time_resolution_hour
            layer.time_resolution_minute = time_resolution_minute
            layer.time_resolution_second = time_resolution_second
            layer.time_default_value_mode = time_default_value_mode
            layer.time_default_value = time_default_value
            layer.time_resolution = time_resolution
            layer.detailed_info_enabled = detailed_info_enabled
            layer.detailed_info_button_title = detailed_info_button_title
            layer.detailed_info_html = detailed_info_html
            try:
                layer.timeout = int(request.POST.get('timeout'))
            except:
                layer.timeout = None
            layer.real_time = real_time
            layer.vector_tile = vector_tile
            layer.update_interval = _update_interval_ms_from_form(request.POST.get('update_interval'))

            params = {}
            params['format'] = format_value

            layer.external_params = json.dumps(params)
            layer.conf = layerConf
            layer.save()
            detailed_info_utils.save_data(layer, detailed_info_data)

            geocopilot_config_raw = request.POST.get('geocopilot_config', '').strip()
            if geocopilot_config_raw and 'gvsigol_plugin_geocopilot' in settings.INSTALLED_APPS:
                try:
                    from gvsigol_plugin_geocopilot.models import LayerGeoCopilotConfig
                    gc_data = json.loads(geocopilot_config_raw)
                    gc_layer_desc = gc_data.get('layer_description', '')
                    gc_fields_list = gc_data.get('fields', [])
                    gc_fields_loaded = bool(gc_data.get('_gc_loaded', True))
                    gc_fields_config = {}
                    for f in gc_fields_list:
                        fname = f.get('name', '')
                        if fname:
                            entry = {
                                'description': f.get('description', ''),
                                'sensitive': bool(f.get('sensitive', False)),
                            }
                            if f.get('fk_table'):
                                entry['fk_table'] = f['fk_table']
                                entry['fk_column'] = f.get('fk_column', '')
                                entry['fk_display_column'] = f.get('fk_display_column', '')
                            gc_fields_config[fname] = entry
                    gc_config, _ = LayerGeoCopilotConfig.objects.get_or_create(
                        layer=layer,
                        defaults={
                            'layer_description': gc_layer_desc,
                            'updated_by': request.user.username,
                        }
                    )
                    gc_config.layer_description = gc_layer_desc
                    # Solo sustituir fields si la UI llegó a cargar la tabla de campos;
                    # si no, conservar la config previa (evita borrarla al Guardar sin abrir la pestaña).
                    if gc_fields_loaded or gc_fields_config:
                        gc_config.fields_config = gc_fields_config
                    gc_config.updated_by = request.user.username
                    gc_config.save()
                    logger.info(
                        "GeoCopilot config guardada capa %s (desc_len=%s, fields=%s, loaded=%s)",
                        layer.id, len(gc_layer_desc or ''), len(gc_fields_config), gc_fields_loaded,
                    )
                except Exception as e:
                    logger.warning(f"Error guardando config GeoCopilot para capa {layer.id}: {e}")

            if 'layer-image' in request.FILES:
                up_file = request.FILES['layer-image']
                path, _ = utils.get_layer_img(layer.id, up_file.name)

                with open(path, 'wb+') as destination:
                    for chunk in up_file.chunks():
                        destination.write(chunk)

            if layer.datastore.type == 'c_ImageMosaic':
                gs.updateImageMosaicTemporal(layer.datastore, layer)


            if ds.type != 'e_WMS':
                gs.setQueryable(workspace, ds.name, ds.type, name, is_queryable)
                if ds.type == 'v_PostGIS':
                    utils.set_time_enabled(gs, layer)
            
            # Actualizar formato MVT en GeoWebCache para capas vectoriales
            if ds.type.startswith('v_'):
                try:
                    updated = gs.update_vector_tile_format(ds.workspace, layer.name, vector_tile)
                    if vector_tile and not updated:
                        messages.warning(
                            request,
                            _('Could not enable vector tile (MVT) format in GeoWebCache for layer "{}". The viewer will not be able to load it as vector tiles.').format(layer.name),
                        )
                except Exception as e:
                    logger.warning(f"No se pudo actualizar formato MVT para capa {layer.name}: {e}")
                    if vector_tile:
                        messages.warning(
                            request,
                            _('Could not enable vector tile (MVT) format in GeoWebCache for layer "{}". The viewer will not be able to load it as vector tiles.').format(layer.name),
                        )

            new_layer_group = LayerGroup.objects.get(id=layer.layer_group_id)

            if old_layer_group.id != new_layer_group.id:
                core_utils.toc_move_layer(layer, old_layer_group)
                gs.createOrUpdateGeoserverLayerGroup(old_layer_group)
                gs.createOrUpdateGeoserverLayerGroup(new_layer_group)

            utils.set_layer_permissions(layer, is_public, assigned_read_roles, assigned_write_roles, assigned_manage_roles)
            if not download_clip.save_layer_clip_config(layer, request.POST, allow_download, is_public):
                messages.warning(request, _('Only Polygon / MultiPolygon layers can be used as quick filters.'))

            # Histórico de cambios: activa/desactiva el disparador de histórico de la capa
            if ds.type == 'v_PostGIS' and 'layer_history_field' in request.POST:
                from gvsigol_services import layer_history
                wanted = 'layer_history' in request.POST
                if wanted != layer_history.is_history_configured(layer):
                    ok_hist, msg_hist = layer_history.set_layer_history(layer, wanted, request.user.username)
                    if ok_hist and msg_hist:
                        messages.success(request, msg_hist)
                    elif not ok_hist:
                        messages.error(request, _('Change history: %(error)s') % {'error': msg_hist})

            if layer.cached:
                # Ensure GWC tile layer exists before WMTS options (sync; async task refreshes options)
                try:
                    tasks.ensure_internal_layer_in_gwc(layer)
                except Exception:
                    logger.exception(
                        'Could not ensure GWC registration for cached layer %s',
                        layer.name,
                    )
                tasks.update_wmts_layer_info.apply_async(args=[layer.id])
            gs.reload_nodes()
        if from_redirect:
            query_string = '?redirect=' + from_redirect
        else:
            query_string = ''
        if redirect_to_layergroup:
            if project_id:
                return HttpResponseRedirect(reverse('layergroup_update_with_project', kwargs={'lgid': layer.layer_group.id, 'project_id': project_id}) + query_string)
            else:
                return HttpResponseRedirect(reverse('layergroup_update', kwargs={'lgid': layer.layer_group.id}) + query_string)
        else:
            return redirect('layer_list')
    else:
        form = LayerUpdateForm(request, layergroup_id=layergroup_id, instance=layer)
        return render(request, 'layer_update.html', _layer_update_build_render_context(
            request, layer, layer_id, layergroup_id, project_id, from_redirect, redirect_to_layergroup, form))

def _layer_history_context(layer, is_view=False):
    """Estado de la casilla «Activar el historial de cambios» de las propiedades de la capa."""
    if layer.datastore.type != 'v_PostGIS' or is_view:
        return None
    try:
        from gvsigol_services import layer_history
        lct = LayerConnectionTrigger.objects.filter(
            layer=layer, trigger__kind=ConnectionTrigger.KIND_HISTORY).select_related('trigger').first()
        available = lct is not None or layer_history.history_trigger_for_layer(layer) is not None
        return {
            'enabled': bool(lct and lct.is_enabled and lct.is_installed),
            'configured': lct is not None,
            'available': available,
            'trigger_name': lct.trigger.name if lct else None,
        }
    except Exception:
        logger.exception('Error reading layer history state')
        return None


def _layer_source_is_view(layer):
    """True si la tabla de origen de la capa es una vista SQL (no se pueden calcular campos en ella)."""
    try:
        dbi, src, schema = layer.get_db_connection()
        with dbi as c:
            return bool(c.is_view(schema, src))
    except Exception as e:
        logger.warning("No se pudo comprobar si la capa %s es vista: %s", layer.id, e)
        return False


def _layer_update_build_render_context(request, layer, layer_id, layergroup_id, project_id, from_redirect, redirect_to_layergroup, form):
    datastore = Datastore.objects.get(id=layer.datastore.id)
    workspace = Workspace.objects.get(id=datastore.workspace_id)

    if layer.external_params:
        params = json.loads(layer.external_params)
        for key in params:
            form.initial[key] = params[key]

    # vector_tile is stored separately; external_params.format stays image/png.
    # Show "vector-tiles" in the Format select when MVT is enabled.
    if getattr(layer, 'vector_tile', False):
        form.initial['format'] = 'vector-tiles'

    try:
        layerConf = ast.literal_eval(layer.conf)
    except Exception:
        layerConf = {}

    date_fields = []
    if layer.type.startswith('v_'):
        layerConf['featuretype'] = layerConf.get('featuretype', {})
        layerConf['featuretype']['max_features'] = layerConf['featuretype'].get('max_features', 0)
    is_view = False
    if layer.type == 'v_PostGIS':
        # La BD del datastore puede ser remota e inaccesible en local (DNS/VPN).
        # No tumbar la ficha de edición: degradar con valores seguros.
        try:
            aux_fields = get_date_fields(layer.id)
            if 'fields' in layerConf:
                for field in layerConf['fields']:
                    for data_field in aux_fields:
                        if field['name'] == data_field:
                            date_fields.append(field)
        except Exception as e:
            logger.warning(
                "layer_update: no se pudieron obtener campos de fecha para capa %s: %s",
                layer_id, e,
            )
        try:
            dbi, src, schema = layer.get_db_connection()
            with dbi as c:
                is_view = c.is_view(schema, src)
        except Exception as e:
            logger.warning(
                "layer_update: no se pudo comprobar si la capa %s es vista: %s",
                layer_id, e,
            )
            is_view = False

    md_uuid = core_utils.get_layer_metadata_uuid(layer)
    plugins_config = core_utils.get_plugins_config()
    html = True
    if layer.detailed_info_html is None or layer.detailed_info_html == '' or layer.detailed_info_html == 'null':
        html = False

    _, layer_image_url = utils.get_layer_img(layer.id, None)
    roles = utils.get_all_user_roles_checked_by_layer(layer)
    return {
        'html': html, 'layer': layer,
        'detailed_info_form': detailed_info_utils.form_context(
            layer, request.POST.get('detailed_info') if request.method == 'POST' else None),
        'ai_layer_description': ai_assist.get(ai_assist.LAYER_DESCRIPTION, request, layer),
        'workspace': workspace,
        'form': form,
        'layer_id': layer_id,
        'layer_conf': layerConf,
        'date_fields': json.dumps(date_fields),

        'layer_md_uuid': md_uuid,
        'plugins_config': plugins_config,
        'layer_image_url': layer_image_url,
        'datastore_type': layer.datastore.type,
        'roles': roles,
        'resource_is_public': layer.public,
        'clip': _layer_clip_context(layer),
        'is_view': is_view,
        'history': _layer_history_context(layer, is_view),
        'redirect_to_layergroup': redirect_to_layergroup,
        'layergroup_id': layergroup_id,
        'project_id': project_id,
        'from_redirect': from_redirect
    }

def get_date_fields(layer_id):
    date_fields = []

    layer = Layer.objects.get(id=int(layer_id))
    datastore = Datastore.objects.get(id=layer.datastore_id)
    workspace = Workspace.objects.get(id=datastore.workspace_id)
    gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
    (ds_type, resource) = gs.getResourceInfo(workspace.name, datastore, layer.name, "json")
    resource_fields = utils.get_alphanumeric_fields(utils.get_fields(resource))
    for f in resource_fields:
        if f['binding'] == 'java.sql.Date':
            date_fields.append(f['name'])
        if f['binding'] == 'java.sql.Timestamp':
            date_fields.append(f['name'])

    return date_fields


@csrf_exempt
@public_api_throttle()
def get_date_fields_from_resource(request):
    if request.method == 'POST':
        resource_name = request.POST.get('name')
        datastore_id = request.POST.get('datastore')

        date_fields = []
        ds = Datastore.objects.get(id=int(datastore_id))
        if not utils.can_use_datastore(request, ds):
            return {
                'date_fields': date_fields,
                'status': 'error',
                'error_message': 'not allowed'
            }
        if ds.type == 'v_PostGIS':
            params = json.loads(ds.connection_params)
            host = params['host']
            port = params['port']
            dbname = params['database']
            user = params['user']
            passwd = params['passwd']
            schema = params.get('schema', 'public')
            i = Introspect(database=dbname, host=host, port=port, user=user, password=passwd)
            layer_defs = i.get_fields_info(resource_name, schema)
            i.close()

            for layer_def in layer_defs:
                if layer_def['type'] == 'date':
                    date_fields.append(layer_def['name'])
                if layer_def['type'].startswith('timestamp'):
                    date_fields.append(layer_def['name'])

        response = {
            'date_fields': date_fields
        }

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')


def layer_autoconfig(layer, featuretype):
    fields = []
    available_languages = []
    for id, language in LANGUAGES:
        available_languages.append(id)

    datastore = layer.datastore
    workspace = datastore.workspace
    server = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
    (ds_type, layer_info) = server.getResourceInfo(workspace.name, datastore, layer.name, "json")
    utils.set_layer_extent(layer, ds_type, layer_info, server)

    # Preservar configuración existente de campos especiales
    existing_conf = layer.conf
    existing_fields_config = {}
    if existing_conf:
        try:
            if isinstance(existing_conf, str):
                existing_conf = ast.literal_eval(existing_conf)
            for field in existing_conf.get('fields', []):
                if field.get('gvsigol_type') == 'link' or field.get('type_params') or field.get('field_format'):
                    existing_fields_config[field['name']] = {
                        'gvsigol_type': field.get('gvsigol_type', ''),
                        'type_params': field.get('type_params', {}),
                        'field_format': field.get('field_format', {})
                    }
        except:
            pass

    layer_conf = {
        'featuretype': featuretype,
        }

    if ds_type  == 'featureType':
        expose_pks = server.datastore_check_exposed_pks(datastore)
        lyr_conf = layer.get_config_manager()
        fields = lyr_conf.get_updated_field_conf(include_pks=expose_pks)
        
        # Agregar campos virtuales (como link) si no se recuperan de la base de datos
        existing_field_names = {field.get('name') for field in fields}
        for field_name, field_config in existing_fields_config.items():
            if field_name not in existing_field_names:
                # Crear campo virtual con configuración básica
                virtual_field = {
                    'name': field_name,
                    'gvsigol_type': field_config['gvsigol_type'],
                    'type_params': field_config['type_params'],
                    'field_format': field_config['field_format'],
                    'visible': True,
                    'infovisible': True,
                    'nullable': True,
                    'mandatory': False,
                    'editable': False,
                    'editableactive': False
                }
            
                for id, language in LANGUAGES:
                    virtual_field['title-' + id] = field_name
                
                fields.append(virtual_field)
        
        # Restaurar configuración de campos especiales para campos existentes
        for field in fields:
            field_name = field.get('name')
            if field_name in existing_fields_config:
                field['gvsigol_type'] = existing_fields_config[field_name]['gvsigol_type']
                field['type_params'] = existing_fields_config[field_name]['type_params']
                field['field_format'] = existing_fields_config[field_name]['field_format']
                if field['gvsigol_type'] == 'link':
                    field['editable'] = False
                    field['editableactive'] = False
        
        layer_conf['fields'] = fields
        layer_conf['form_groups'] = _parse_form_groups([], fields)
    layer.conf = layer_conf

def _parse_form_groups(form_groups, fields):
    if not(isinstance(form_groups, list)) or len(form_groups) == 0:
        form_groups = [{
            'name': 'group1'
        }]
    all_fields = { f.get('name'): True for f in fields }
    # ensure all fields and translations are present

    for group in form_groups:
        group_fields = group.get('fields', [])
        for field in group_fields:
            if all_fields.get(field):
                del all_fields[field]
            else:
                group_fields.remove(field)
        for id, language in LANGUAGES:
            title_lang = 'title-'+id
            if group.get(title_lang) is None or not str(group.get(title_lang, '')).strip():
                group[title_lang] = utils.get_field_title_for_lang(group, id, '')
        group['fields'] = group_fields
    group0_fields = form_groups[0].get("fields", [])
    for f in all_fields:
        group0_fields.append(f)
    form_groups[0]["fields"] = group0_fields
    return form_groups


# Referencia a otra tabla en las reglas topológicas: solo «esquema.tabla» con
# identificadores simples. Estos valores llegan del formulario o de la API y se
# interpolan en el SQL de la función del trigger, así que no se admite nada más.
_TOPOLOGY_RELATION_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$')


def _topology_relation_parts(value):
    """Devuelve (esquema, tabla) si value es una referencia válida; None si no."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not _TOPOLOGY_RELATION_RE.match(value):
        return None
    schema_name, table_name = value.split('.', 1)
    return schema_name, table_name


def _topology_quote_ident(name):
    """Entrecomilla un identificador SQL (equivale a quote_ident de PostgreSQL)."""
    return '"' + str(name).replace('"', '""') + '"'


def _topology_quoted_relation(value):
    """«esquema.tabla» validada y entrecomillada; None si no es válida."""
    parts = _topology_relation_parts(value)
    if not parts:
        return None
    return '{}.{}'.format(_topology_quote_ident(parts[0]), _topology_quote_ident(parts[1]))


def _generate_topology_trigger_sql(rule_type, layer, **kwargs):
    """
    Genera el SQL para crear triggers topológicos dinámicamente
    """
    try:
        # Obtener información de la capa
        i, source_name, schema = layer.get_db_connection()
        table_name = source_name if source_name else layer.name
        full_table_name = f"{schema}.{table_name}"
        
        # Obtener la primary key y el campo de geometría dinámicamente
        with i as conn:
            pk_columns = conn.get_pk_columns(table_name, schema)
            geom_columns = conn.get_geometry_columns(table_name, schema)
            geom_columns_info = conn.get_geometry_columns_info(table_name, schema)
        
        # Validar que existan PK y geometría
        if not pk_columns:
            raise Exception(f"No se encontró primary key para la tabla {full_table_name}")
        if not geom_columns:
            raise Exception(f"No se encontró campo de geometría para la tabla {full_table_name}")
        
        # Usar la primera PK y primera columna de geometría (normalmente solo hay una de cada)
        pk_field = pk_columns[0]
        geom_field = geom_columns[0]
        
        # Obtener el SRID de la geometría para determinar la precisión del SnapToGrid
        layer_srid = None
        if geom_columns_info and len(geom_columns_info) > 0:
            # geom_columns_info[0][4] es el SRID (posición 4 en la tupla)
            layer_srid = geom_columns_info[0][4]
        
        # Determinar la precisión y tipo de SRID usando el archivo crs_definitions.json
        snap_precision = 0.001  # Default para métrico
        is_geographic = False  # Default: asumir proyectado (metros)
        if layer_srid:
            try:
                import json
                import os
                crs_file_path = os.path.join(settings.BASE_DIR, 'gvsigol', 'crs_definitions.json')
                with open(crs_file_path, 'r', encoding='utf-8') as f:
                    crs_definitions = json.load(f)
                
                srid_str = str(layer_srid)
                if srid_str in crs_definitions:
                    units = crs_definitions[srid_str].get('units', '')
                    if units == 'degrees':
                        # Sistema geográfico (grados decimales) - usar precisión muy alta
                        snap_precision = 0.000000001
                        is_geographic = True
                    elif units == 'meters':
                        # Sistema métrico (metros) - usar precisión al milímetro
                        snap_precision = 0.001
                        is_geographic = False
                    else:
                        # Default para unidades desconocidas
                        snap_precision = 0.001
                        is_geographic = False
                        logger.warning(f"Unidades desconocidas '{units}' para SRID {layer_srid}, usando precisión métrica por defecto")
                else:
                    logger.warning(f"SRID {layer_srid} no encontrado en crs_definitions.json, usando precisión métrica por defecto")
            except Exception as e:
                logger.error(f"Error leyendo crs_definitions.json para SRID {layer_srid}: {str(e)}")
                snap_precision = 0.001  # Default seguro
                is_geographic = False
        
        logger.info(f"Generando trigger {rule_type} para tabla {full_table_name}: PK='{pk_field}', Geom='{geom_field}', SRID={layer_srid}, SnapToGrid precision={snap_precision}")
        
        # Nombres únicos para funciones y triggers (con esquema para la función)
        function_name_simple = f"{rule_type}_{table_name.lower()}"
        function_name = f"{schema}.{function_name_simple}"
        trigger_name = f"trigger_{rule_type}_{table_name.lower()}"
        
        if rule_type == "must_not_overlaps":
            if is_geographic:
                dwithin_clause = f"ST_DWithin(NEW.{geom_field}::geography, {geom_field}::geography, radio)"
            else:
                dwithin_clause = f"ST_DWithin(NEW.{geom_field}, {geom_field}, radio)"
            
            # SQL para función MUST NOT OVERLAPS
            function_sql = f"""
            CREATE OR REPLACE FUNCTION {function_name}()
            RETURNS TRIGGER AS
            $$
            DECLARE
                radio INTEGER := 1;
                snap_precision NUMERIC := {snap_precision};
                area_eps_m2 NUMERIC := 0.001;
                length_eps_m NUMERIC := 0.02;
                conflicting_id TEXT;
                overlap_geom GEOMETRY;
                overlap_area NUMERIC;
                overlap_geojson TEXT;
                error_message TEXT;
                intersection_dimension INTEGER;
            BEGIN
                -- Buscar overlaps usando ST_Relate con patrones DE-9IM específicos.
                -- Para polígonos añadimos además una comprobación de área de intersección
                -- positiva para cubrir casos de contains/within donde no se cruzan bordes.
                -- Aplicamos SnapToGrid al milímetro para evitar problemas de precisión.
                SELECT {pk_field}::TEXT, 
                       ST_Intersection(ST_SnapToGrid(NEW.{geom_field}, {snap_precision}), ST_SnapToGrid({geom_field}, {snap_precision})),
                       ST_Area(ST_Intersection(ST_SnapToGrid(NEW.{geom_field}, {snap_precision}), ST_SnapToGrid({geom_field}, {snap_precision}))),
                       ST_Dimension(ST_Intersection(ST_SnapToGrid(NEW.{geom_field}, {snap_precision}), ST_SnapToGrid({geom_field}, {snap_precision})))
                INTO conflicting_id, overlap_geom, overlap_area, intersection_dimension
                FROM {full_table_name}
                WHERE {dwithin_clause} -- Optimización espacial (geography para geográfico, geometry para proyectado)
                  AND (
                        -- Patrón para overlaps reales (interior-interior se intersecta): 'T*T***T**'
                       ST_Relate(ST_SnapToGrid(NEW.{geom_field}, {snap_precision}), ST_SnapToGrid({geom_field}, {snap_precision}), 'T*T***T**')
                        OR
                        -- Patrón para geometrías idénticas: 'T*F**FFF*' (igualdad)
                       ST_Relate(ST_SnapToGrid(NEW.{geom_field}, {snap_precision}), ST_SnapToGrid({geom_field}, {snap_precision}), 'T*F**FFF*')
                        OR
                        -- Captura polígonos contenidos o contenedores con solape de área real.
                       COALESCE(
                           ST_Area(
                               ST_Intersection(
                                   ST_SnapToGrid(NEW.{geom_field}, {snap_precision}),
                                   ST_SnapToGrid({geom_field}, {snap_precision})
                               )
                           ),
                           0
                       ) > area_eps_m2
                  )
                  AND {pk_field} <> NEW.{pk_field} -- Excluir el registro actual en caso de actualización
                LIMIT 1;

                -- Si hay solapamiento real, generar mensaje de error detallado
                IF conflicting_id IS NOT NULL THEN
                    -- Obtener la geometría completa del solape como GEOJSON en el SRID nativo de la layer
                    SELECT ST_AsGeoJSON(overlap_geom)
                    INTO overlap_geojson;
                    
                    -- Construir mensaje de error estructurado con GEOJSON
                    error_message := 'TOPOLOGY ERROR: Geometry overlaps with existing feature. ' ||
                                    'Overlap area: ' || COALESCE(overlap_area::TEXT, 'NULL') || ' sq units. ' ||
                                    'Overlap geometry: ##' || COALESCE(overlap_geojson, 'NULL') || '##.';
                    
                    -- Lanzar excepción con información detallada
                    RAISE EXCEPTION '%', error_message;
                END IF;

                -- Si no hay solapamiento, continuar con la inserción/actualización
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
            
            # SQL para trigger
            trigger_sql = f"""
            CREATE TRIGGER {trigger_name}
            BEFORE INSERT OR UPDATE ON {full_table_name}
            FOR EACH ROW
            EXECUTE FUNCTION {function_name}();
            """
            
            return {
                'function_sql': function_sql,
                'trigger_sql': trigger_sql,
                'function_name': function_name,
                'function_name_simple': function_name_simple,
                'trigger_name': trigger_name,
                'table_name': full_table_name,
                'schema': schema,
                'pk_field': pk_field,
                'geom_field': geom_field
            }
        
        elif rule_type == "must_not_have_gaps":
            radio = 500  # metros
            buffer_mm = 0.001  # 1 mm en metros
            
            if is_geographic:
                dwithin_clause_existing = f"ST_DWithin({geom_field}::geography, NEW.{geom_field}::geography, radio)"
                buffer_expr = f"ST_Buffer(NEW.{geom_field}::geography, buffer_mm)::geometry"
                remaining_geom_expr = "remaining_geom.geom"
            else:
                dwithin_clause_existing = f"ST_DWithin({geom_field}, NEW.{geom_field}, radio)"
                buffer_expr = f"ST_Buffer(NEW.{geom_field}, buffer_mm)"
                remaining_geom_expr = "remaining_geom.geom"
            
            # SQL para función MUST NOT HAVE GAPS
            function_sql = f"""
            CREATE OR REPLACE FUNCTION {function_name}()
            RETURNS TRIGGER AS $$
            DECLARE
                bounding_geom geometry;
                bounding_line geometry;
                area_unida geometry;
                area_resto geometry;
                area_final geometry;
                radio INTEGER := {radio};
                buffer_mm NUMERIC := {buffer_mm};
                gap_geom geometry;
                gap_geojson TEXT;
                error_message TEXT;
            BEGIN
                -- Paso 1: Generar el Convex Hull de los polígonos existentes dentro del radio (incluyendo el nuevo)
                -- Trabajamos en el SRID original para evitar mezclas
                SELECT ST_ConvexHull(ST_Union(geom_union)) INTO bounding_geom
                FROM (
                    SELECT {geom_field} as geom_union FROM {full_table_name} 
                    WHERE {dwithin_clause_existing}
                    AND {pk_field} <> NEW.{pk_field} -- se excluye por si es una actualizacion solo contar con la nueva modificación
                    UNION ALL
                    SELECT NEW.{geom_field} as geom_union
                ) AS combined_geoms;

                -- Paso 2: Generar el límite (línea) del Convex Hull
                bounding_line := ST_Boundary(bounding_geom);
                
                -- Paso 3: Unir todas las geometrías existentes dentro del radio
                SELECT ST_Union({geom_field}) INTO area_unida
                FROM {full_table_name}
                WHERE {dwithin_clause_existing}
                AND {pk_field} <> NEW.{pk_field};

                -- Restar del Bounding Box la geometría unida y la nueva geometría
                -- Usar ST_GeomFromText con el mismo SRID que bounding_geom
                area_resto := ST_Difference(bounding_geom, COALESCE(area_unida, ST_SetSRID(ST_GeomFromText('POLYGON EMPTY'), ST_SRID(bounding_geom))));
                IF area_resto IS NOT NULL THEN
                    area_resto := ST_Difference(area_resto, NEW.{geom_field});
                END IF;

                -- Paso 4: Descartar los polígonos que toquen el límite del Bounding Box
                WITH desempacados AS (
                    SELECT (ST_Dump(area_resto)).geom AS geometry
                )
                SELECT ST_Union(geometry) INTO area_final
                FROM desempacados
                WHERE NOT ST_Touches(geometry, bounding_line);

                -- Paso 5: Comprobar si alguna de las geometrías restantes interseca con el nuevo polígono con un buffer de 1 mm
                -- El buffer es necesario porque el Touches no detecta nada por cuestiones decimales.
                -- Trabajamos en el SRID nativo usando geography para geográfico o geometry para proyectado
                SELECT {remaining_geom_expr} INTO gap_geom
                FROM (
                    SELECT (ST_Dump(area_final)).geom AS geom
                ) AS remaining_geom
                WHERE ST_Intersects(
                    {remaining_geom_expr}, -- Geometrías restantes en SRID nativo
                    {buffer_expr} -- Buffer de 1 mm (geography para geográfico, geometry para proyectado)
                )
                LIMIT 1;

                -- Si se detecta un hueco, generar mensaje de error con GeoJSON
                IF gap_geom IS NOT NULL THEN
                    -- Obtener la geometría del hueco como GEOJSON en el SRID nativo de la layer
                    SELECT ST_AsGeoJSON(gap_geom)
                    INTO gap_geojson;
                    
                    -- Construir mensaje de error estructurado con GEOJSON
                    error_message := 'TOPOLOGY ERROR: New geometry creates a gap in the layer coverage. ' ||
                                    'Gap geometry: ##' || COALESCE(gap_geojson, 'NULL') || '##.';
                    
                    -- Lanzar excepción con información detallada
                    RAISE EXCEPTION '%', error_message;
                END IF;

                -- Si no hay huecos, continuar con la operación
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
            
            # SQL para trigger
            trigger_sql = f"""
            CREATE TRIGGER {trigger_name}
            BEFORE INSERT OR UPDATE ON {full_table_name}
            FOR EACH ROW
            EXECUTE FUNCTION {function_name}();
            """
            
            return {
                'function_sql': function_sql,
                'trigger_sql': trigger_sql,
                'function_name': function_name,
                'function_name_simple': function_name_simple,
                'trigger_name': trigger_name,
                'table_name': full_table_name,
                'schema': schema,
                'pk_field': pk_field,
                'geom_field': geom_field
            }
        
        # Aquí se pueden añadir más tipos de reglas en el futuro
        
        elif rule_type == "must_not_overlap_with":
            # SQL para función MUST NOT OVERLAP WITH
            overlap_geom_fields = kwargs.get('overlap_geom_fields', {})
            overlap_srids = kwargs.get('overlap_srids', {})
            
            if not overlap_geom_fields:
                logger.error(f"overlap_geom_fields es requerido para la regla must_not_overlap_with")
                return None
            
            # Construir la consulta dinámica para cada tabla en overlap_layers
            overlap_checks = []
            for layer_name, overlap_geom_field_raw in overlap_geom_fields.items():
                overlap_relation = _topology_quoted_relation(layer_name)
                if not overlap_relation:
                    logger.error(f"overlap_layer no válida (se espera esquema.tabla): {layer_name!r}")
                    return None
                overlap_srid = overlap_srids.get(layer_name)
                if overlap_srid is not None:
                    overlap_srid = int(overlap_srid)
                overlap_geom_field = _topology_quote_ident(overlap_geom_field_raw)

                needs_transform = (overlap_srid is not None and layer_srid is not None and overlap_srid != layer_srid)
                
                if needs_transform and layer_srid:
                    overlap_geom_expr = f"ST_Transform({overlap_geom_field}, {layer_srid})"
                else:
                    overlap_geom_expr = overlap_geom_field
                
                overlap_check = f"""
                    -- Comprobar solapamiento con {layer_name}
                    SELECT 1
                    INTO result
                    FROM {overlap_relation}
                    WHERE ST_DWithin(ST_Transform(NEW.{geom_field}, 3857), ST_Transform({overlap_geom_field}, 3857), radio) 
                      AND ST_Intersects(ST_SnapToGrid(NEW.{geom_field}, {snap_precision}), ST_SnapToGrid({overlap_geom_expr}, {snap_precision}))
                      AND NOT ST_Touches(ST_SnapToGrid(NEW.{geom_field}, {snap_precision}), ST_SnapToGrid({overlap_geom_expr}, {snap_precision}))
                    LIMIT 1;

                    -- Si encuentra un solapamiento, lanza una excepción
                    IF result = 1 THEN
                        -- Obtener geometría del solapamiento para el error en el SRID nativo de la layer
                        SELECT ST_AsGeoJSON(ST_Intersection(NEW.{geom_field}, {overlap_geom_expr}))
                        INTO overlap_geojson
                        FROM {overlap_relation}
                        WHERE ST_DWithin(ST_Transform(NEW.{geom_field}, 3857), ST_Transform({overlap_geom_field}, 3857), radio) 
                          AND ST_Intersects(ST_SnapToGrid(NEW.{geom_field}, {snap_precision}), ST_SnapToGrid({overlap_geom_expr}, {snap_precision}))
                          AND NOT ST_Touches(ST_SnapToGrid(NEW.{geom_field}, {snap_precision}), ST_SnapToGrid({overlap_geom_expr}, {snap_precision}))
                        LIMIT 1;
                        
                        error_message := 'TOPOLOGY ERROR: Geometry overlaps with layer ' || '{layer_name.replace(".", "-")}' || '. ' ||
                                        'Overlap geometry: ##' || COALESCE(overlap_geojson, 'NULL') || '##.';
                        RAISE EXCEPTION '%', error_message;
                    END IF;
                    
                    -- Resetear result para la siguiente verificación
                    result := NULL;"""
                overlap_checks.append(overlap_check)
            
            # Unir todas las verificaciones
            all_overlap_checks = ''.join(overlap_checks)
            
            function_sql = f"""
            CREATE OR REPLACE FUNCTION {function_name}()
            RETURNS TRIGGER AS
            $$
            DECLARE
                result INTEGER;  -- Variable para almacenar el resultado de la consulta
                radio INTEGER := 1; -- Definir el radio como variable
                snap_precision NUMERIC := {snap_precision};
                error_message TEXT;
                overlap_geojson TEXT;
            BEGIN
                {all_overlap_checks}

                -- Si no hay solapamiento, continuar con la inserción/actualización
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
            
            # SQL para trigger
            trigger_sql = f"""
            CREATE TRIGGER {trigger_name}
            BEFORE INSERT OR UPDATE ON {full_table_name}
            FOR EACH ROW
            EXECUTE FUNCTION {function_name}();
            """
            
            return {
                'function_sql': function_sql,
                'trigger_sql': trigger_sql,
                'function_name': function_name,
                'function_name_simple': function_name_simple,
                'trigger_name': trigger_name,
                'table_name': full_table_name,
                'schema': schema,
                'pk_field': pk_field,
                'geom_field': geom_field,
                'overlap_geom_fields': overlap_geom_fields
            }
        
        elif rule_type == "must_be_covered_by":
            # SQL para función MUST BE COVERED BY
            covered_by_layer = kwargs.get('covered_by_layer')
            covered_geom_field = kwargs.get('covered_geom_field')
            covered_srid = kwargs.get('covered_srid')
            
            if not covered_by_layer:
                logger.error(f"covered_by_layer es requerido para la regla must_be_covered_by")
                return None
            
            if not covered_geom_field:
                logger.error(f"covered_geom_field es requerido para la regla must_be_covered_by")
                return None
            
            # Validar y entrecomillar schema.tabla de la capa de cobertura
            covered_relation = _topology_quoted_relation(covered_by_layer)
            if not covered_relation:
                logger.error(f"covered_by_layer no válida (se espera esquema.tabla): {covered_by_layer!r}")
                return None
            covered_geom_field = _topology_quote_ident(covered_geom_field)
            if covered_srid is not None:
                covered_srid = int(covered_srid)

            needs_transform = (covered_srid is not None and layer_srid is not None and covered_srid != layer_srid)
            
            if needs_transform and layer_srid:
                covered_geom_expr = f"ST_Transform({covered_geom_field}, {layer_srid})"
            else:
                covered_geom_expr = covered_geom_field
            
            function_sql = f"""
            CREATE OR REPLACE FUNCTION {function_name}()
            RETURNS TRIGGER AS
            $$
            DECLARE
                radio INTEGER := 1; -- Definir el radio como variable
                snap_precision NUMERIC := {snap_precision};
                error_message TEXT;
                uncovered_geom GEOMETRY;
                uncovered_geojson TEXT;
                covering_union GEOMETRY;
            BEGIN
                -- Obtener la unión de todas las geometrías que podrían cubrir la nueva geometría
                SELECT ST_Union({covered_geom_expr})
                INTO covering_union
                FROM {covered_relation}
                WHERE ST_DWithin(ST_Transform(NEW.{geom_field}, 3857), ST_Transform({covered_geom_field}, 3857), radio)
                  AND ST_Intersects(ST_SnapToGrid({covered_geom_expr}, {snap_precision}), ST_SnapToGrid(NEW.{geom_field}, {snap_precision}));

                -- Si hay geometrías que intersectan, calcular la parte no cubierta
                IF covering_union IS NOT NULL THEN
                    -- Calcular la diferencia: parte de la nueva geometría que NO está cubierta
                    uncovered_geom := ST_Difference(NEW.{geom_field}, covering_union);
                    
                    -- Si queda alguna parte sin cubrir, es un error
                    IF uncovered_geom IS NOT NULL AND NOT ST_IsEmpty(uncovered_geom) THEN
                        -- Obtener la geometría no cubierta como GEOJSON en el SRID nativo de la layer
                        SELECT ST_AsGeoJSON(uncovered_geom)
                        INTO uncovered_geojson;
                        
                        -- Construir mensaje de error estructurado con GEOJSON
                        error_message := 'TOPOLOGY ERROR: Geometry is not covered by any feature in the reference layer. ' ||
                                        'Uncovered geometry: ##' || COALESCE(uncovered_geojson, 'NULL') || '##.';
                        
                        -- Lanzar excepción con información detallada
                        RAISE EXCEPTION '%', error_message;
                    END IF;
                ELSE
                    -- No hay geometrías que intersecten, toda la nueva geometría está sin cubrir
                    SELECT ST_AsGeoJSON(NEW.{geom_field})
                    INTO uncovered_geojson;
                    
                    -- Construir mensaje de error estructurado con GEOJSON
                    error_message := 'TOPOLOGY ERROR: Geometry is not covered by any feature in the reference layer. ' ||
                                    'Uncovered geometry: ##' || COALESCE(uncovered_geojson, 'NULL') || '##.';
                    
                    -- Lanzar excepción con información detallada
                    RAISE EXCEPTION '%', error_message;
                END IF;

                -- Si la geometría está completamente cubierta, continuar con la inserción/actualización
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
            
            # SQL para trigger
            trigger_sql = f"""
            CREATE TRIGGER {trigger_name}
            BEFORE INSERT OR UPDATE ON {full_table_name}
            FOR EACH ROW
            EXECUTE FUNCTION {function_name}();
            """
            
            return {
                'function_sql': function_sql,
                'trigger_sql': trigger_sql,
                'function_name': function_name,
                'function_name_simple': function_name_simple,
                'trigger_name': trigger_name,
                'table_name': full_table_name,
                'schema': schema,
                'pk_field': pk_field,
                'geom_field': geom_field,
                'covered_by_layer': covered_by_layer,
                'covered_geom_field': covered_geom_field
            }
        
        elif rule_type == "must_be_contiguous":
            # SQL para función MUST BE CONTIGUOUS
            contiguous_tolerance = kwargs.get('contiguous_tolerance', 1.0)  # Default del modelo
            
            if is_geographic:
                # Para SRID geográfico (grados): usar geography para distancias en metros
                relate_expr_new = f"ST_SnapToGrid(NEW.{geom_field}, {snap_precision})"
                relate_expr_existing = f"ST_SnapToGrid({geom_field}, {snap_precision})"
                distance_expr = f"ST_Distance(vertex::geography, {geom_field}::geography)"
            else:
                # Para SRID proyectado: usar geometry directamente (ya está en metros)
                relate_expr_new = f"ST_SnapToGrid(NEW.{geom_field}, {snap_precision})"
                relate_expr_existing = f"ST_SnapToGrid({geom_field}, {snap_precision})"
                distance_expr = f"ST_Distance(vertex, {geom_field})"
            
            function_sql = f"""
            CREATE OR REPLACE FUNCTION {function_name}()
            RETURNS TRIGGER AS
            $$
            DECLARE
                tolerance NUMERIC := {contiguous_tolerance};
                snap_precision NUMERIC := {snap_precision};
                error_message TEXT;
                problem_geojson TEXT;
                valid_vertex_count INTEGER := 0;
                vertex geometry;
                min_distance NUMERIC;
                vertex_counter INTEGER := 0;
                total_points INTEGER;
                closest_invalid_vertex geometry;
                closest_invalid_distance NUMERIC := 999999;
            BEGIN
                -- PASO 1: ¿Toca por borde en el SRID nativo? → VÁLIDO inmediatamente
                IF EXISTS (
                    SELECT 1
                    FROM {full_table_name}
                    WHERE ST_Relate(
                        {relate_expr_new},
                        {relate_expr_existing}, 
                        'F***1****') -- Toca por borde
                    AND {pk_field} <> NEW.{pk_field}
                ) THEN
                    RETURN NEW;
                END IF;

                -- PASO 2: Contar vértices dentro de tolerancia (en metros) - SIN DUPLICADOS
                -- Contar total de puntos
                SELECT ST_NPoints(NEW.{geom_field}) INTO total_points;
                
                FOR vertex IN
                    SELECT (ST_DumpPoints(NEW.{geom_field})).geom
                LOOP
                    vertex_counter := vertex_counter + 1;
                    
                    -- Saltar el último punto (que es igual al primero)
                    IF vertex_counter >= total_points THEN
                        EXIT;
                    END IF;
                    
                    -- Calcular distancia mínima de este vértice a CUALQUIER geometría existente
                    SELECT MIN({distance_expr})
                    INTO min_distance
                    FROM {full_table_name}
                    WHERE {pk_field} <> NEW.{pk_field};
                    
                    -- Si está dentro de tolerancia, contarlo
                    IF min_distance IS NOT NULL AND min_distance <= tolerance THEN
                        valid_vertex_count := valid_vertex_count + 1;
                        
                        -- Optimización: si ya tenemos 2, no necesitamos más
                        IF valid_vertex_count >= 2 THEN
                            RETURN NEW;
                        END IF;
                    ELSE
                        -- Este vértice NO cumple tolerancia, ¿es el más cercano a cumplirla?
                        IF min_distance IS NOT NULL AND min_distance < closest_invalid_distance THEN
                            closest_invalid_distance := min_distance;
                            closest_invalid_vertex := vertex;
                        END IF;
                    END IF;
                END LOOP;
                
                -- PASO 3: No hay suficientes vértices cercanos → ERROR
                -- Devolver el vértice que NO cumple tolerancia pero está más cerca de cumplirla
                IF closest_invalid_vertex IS NOT NULL THEN
                    -- El vértice ya está en el SRID nativo
                    SELECT ST_AsGeoJSON(closest_invalid_vertex)
                    INTO problem_geojson;
                    
                    error_message := 'TOPOLOGY ERROR: Geometry is not contiguous. Only ' || valid_vertex_count || 
                                    ' vertices within tolerance (' || tolerance || 'm), minimum required: 2. ' ||
                                    'Closest vertex that violates tolerance (distance: ' || ROUND(closest_invalid_distance, 2) || 'm): ##' || 
                                    COALESCE(problem_geojson, 'NULL') || '##.';
                ELSE
                    -- Fallback al centroide si no se encontró ningún vértice inválido
                    -- El centroide ya está en el SRID nativo
                    SELECT ST_AsGeoJSON(ST_Centroid(NEW.{geom_field}))
                    INTO problem_geojson;
                    
                    error_message := 'TOPOLOGY ERROR: Geometry is not contiguous. Only ' || valid_vertex_count || 
                                    ' vertices within tolerance (' || tolerance || 'm), minimum required: 2. ' ||
                                    'Geometry centroid: ##' || COALESCE(problem_geojson, 'NULL') || '##.';
                END IF;
                
                RAISE EXCEPTION '%', error_message;
            END;
            $$ LANGUAGE plpgsql;

            """
            
            # SQL para trigger
            trigger_sql = f"""
            CREATE TRIGGER {trigger_name}
            BEFORE INSERT OR UPDATE ON {full_table_name}
            FOR EACH ROW
            EXECUTE FUNCTION {function_name}();
            """
            
            return {
                'function_sql': function_sql,
                'trigger_sql': trigger_sql,
                'function_name': function_name,
                'function_name_simple': function_name_simple,
                'trigger_name': trigger_name,
                'table_name': full_table_name,
                'schema': schema,
                'pk_field': pk_field,
                'geom_field': geom_field,
                'contiguous_tolerance': contiguous_tolerance
            }
        
        else:
            logger.warning(f"Tipo de regla topológica no implementada: {rule_type}")
            return None
            
    except Exception as e:
        logger.error(f"Error generando SQL para trigger {rule_type}: {str(e)}")
        return None

def _apply_topology_trigger(layer, rule_type, **kwargs):
    """
    Aplica un trigger topológico a una capa
    """
    try:
        # Obtener conexión a la base de datos
        i, source_name, schema = layer.get_db_connection()
        
        with i as conn:
            # Para la regla must_be_covered_by, obtener el campo geometría y SRID de la tabla de cobertura
            if rule_type == "must_be_covered_by":
                covered_by_layer = kwargs.get('covered_by_layer')
                
                covered_parts = _topology_relation_parts(covered_by_layer)
                if not covered_parts:
                    logger.error(f"covered_by_layer no válida (se espera esquema.tabla): {covered_by_layer!r}")
                    return False
                if covered_parts:
                    covered_schema, covered_table = covered_parts
                    
                    covered_geom_columns = conn.get_geometry_columns(covered_table, covered_schema)
                    
                    if not covered_geom_columns:
                        logger.error(f"No se encontró campo de geometría para la tabla de cobertura {covered_by_layer}")
                        return False
                    
                    covered_geom_field = covered_geom_columns[0]
                    kwargs['covered_geom_field'] = covered_geom_field
                    
                    # Obtener el SRID de la capa de cobertura
                    covered_geom_columns_info = conn.get_geometry_columns_info(covered_table, covered_schema)
                    covered_srid = None
                    if covered_geom_columns_info and len(covered_geom_columns_info) > 0:
                        for geom_info in covered_geom_columns_info:
                            if geom_info[2] == covered_geom_field:  # geom_info[2] es el nombre de la columna
                                covered_srid = geom_info[4]  # geom_info[4] es el SRID
                                break
                    
                    kwargs['covered_srid'] = covered_srid
                    logger.info(f"Campo geometría de tabla de cobertura {covered_by_layer}: '{covered_geom_field}', SRID: {covered_srid}")
            
            # Para la regla must_not_overlap_with, obtener los campos geometría y SRID de las tablas objetivo
            elif rule_type == "must_not_overlap_with":
                overlap_layers = kwargs.get('overlap_layers', [])
                logger.info(f"Processing must_not_overlap_with for layer {layer.id} with overlap_layers: {overlap_layers}")
                overlap_geom_fields = {}
                overlap_srids = {}
                
                for layer_name in overlap_layers:
                    logger.info(f"Processing overlap layer: {layer_name}")
                    overlap_parts = _topology_relation_parts(layer_name)
                    if overlap_parts:
                        overlap_schema, overlap_table = overlap_parts
                        logger.info(f"Split layer {layer_name} into schema: {overlap_schema}, table: {overlap_table}")
                        
                        overlap_geom_columns = conn.get_geometry_columns(overlap_table, overlap_schema)
                        logger.info(f"Found geometry columns for {layer_name}: {overlap_geom_columns}")
                        
                        if not overlap_geom_columns:
                            logger.error(f"No se encontró campo de geometría para la tabla {layer_name}")
                            return False
                        
                        overlap_geom_field = overlap_geom_columns[0]
                        overlap_geom_fields[layer_name] = overlap_geom_field
                        
                        overlap_geom_columns_info = conn.get_geometry_columns_info(overlap_table, overlap_schema)
                        overlap_srid = None
                        if overlap_geom_columns_info and len(overlap_geom_columns_info) > 0:
                            for geom_info in overlap_geom_columns_info:
                                if geom_info[2] == overlap_geom_field:  # geom_info[2] es el nombre de la columna
                                    overlap_srid = geom_info[4]  # geom_info[4] es el SRID
                                    break
                        
                        overlap_srids[layer_name] = overlap_srid
                        logger.info(f"Campo geometría de tabla {layer_name}: '{overlap_geom_field}', SRID: {overlap_srid}")
                    else:
                        logger.error(f"overlap_layer no válida (se espera esquema.tabla): {layer_name!r}")
                        return False
                
                kwargs['overlap_geom_fields'] = overlap_geom_fields
                kwargs['overlap_srids'] = overlap_srids
            
            trigger_info = _generate_topology_trigger_sql(rule_type, layer, **kwargs)
            if not trigger_info:
                return False
            
            # Establecer search_path para asegurar el esquema correcto
            conn.cursor.execute(f"SET search_path TO {trigger_info['schema']}, public;")
            
            # Primero eliminar trigger y función si existen (para evitar conflictos)
            _remove_topology_trigger_internal(conn, trigger_info)
            
            # Crear función
            conn.cursor.execute(trigger_info['function_sql'])
            logger.info(f"Función topológica creada: {trigger_info['function_name']}")
            
            # Crear trigger
            conn.cursor.execute(trigger_info['trigger_sql'])
            logger.info(f"Trigger topológico creado: {trigger_info['trigger_name']} en {trigger_info['table_name']}")
            
            return True
            
    except Exception as e:
        logger.error(f"Error aplicando trigger {rule_type} para capa {layer.id}: {str(e)}")
        return False

def _remove_topology_trigger(layer, rule_type, **kwargs):
    """
    Elimina un trigger topológico de una capa
    """
    try:
        # Para eliminación, solo necesitamos los nombres, no toda la generación de SQL
        trigger_info = _get_topology_trigger_names(layer, rule_type)
        if not trigger_info:
            return False
        
        # Obtener conexión a la base de datos
        i, source_name, schema = layer.get_db_connection()
        
        with i as conn:
            # Establecer search_path para asegurar el esquema correcto
            conn.cursor.execute(f"SET search_path TO {trigger_info['schema']}, public;")
            return _remove_topology_trigger_internal(conn, trigger_info)
            
    except Exception as e:
        logger.error(f"Error eliminando trigger {rule_type} para capa {layer.id}: {str(e)}")
        return False

def _remove_topology_trigger_internal(conn, trigger_info):
    """
    Función interna para eliminar trigger y función
    """
    try:
        # Eliminar trigger si existe
        drop_trigger_sql = f"DROP TRIGGER IF EXISTS {trigger_info['trigger_name']} ON {trigger_info['table_name']};"
        conn.cursor.execute(drop_trigger_sql)
        logger.info(f"Trigger eliminado: {trigger_info['trigger_name']}")
        
        # Eliminar función si existe
        drop_function_sql = f"DROP FUNCTION IF EXISTS {trigger_info['function_name']}();"
        conn.cursor.execute(drop_function_sql)
        logger.info(f"Función eliminada: {trigger_info['function_name']}")
        
        return True
        
    except Exception as e:
        logger.error(f"Error en _remove_topology_trigger_internal: {str(e)}")
        return False

def _apply_topology_triggers_for_layer(layer, topology_config):
    """
    Aplica o elimina triggers topológicos según la configuración de la capa
    """
    try:
        # MUST NOT OVERLAPS
        if topology_config.no_overlap:
            success = _apply_topology_trigger(layer, "must_not_overlaps")
            if not success:
                logger.error(f"Fallo al aplicar trigger must_not_overlaps para capa {layer.id}")
        else:
            success = _remove_topology_trigger(layer, "must_not_overlaps")
            if not success:
                logger.warning(f"Fallo al eliminar trigger must_not_overlaps para capa {layer.id}")
        
        # MUST NOT HAVE GAPS
        if topology_config.no_gaps:
            success = _apply_topology_trigger(layer, "must_not_have_gaps")
            if not success:
                logger.error(f"Fallo al aplicar trigger must_not_have_gaps para capa {layer.id}")
        else:
            success = _remove_topology_trigger(layer, "must_not_have_gaps")
            if not success:
                logger.warning(f"Fallo al eliminar trigger must_not_have_gaps para capa {layer.id}")
        
        # Aquí se pueden añadir más reglas en el futuro:
        
        # MUST BE COVERED BY
        if topology_config.must_be_covered_by:
            if topology_config.covered_by_layer:
                success = _apply_topology_trigger(layer, "must_be_covered_by", covered_by_layer=topology_config.covered_by_layer)
                if not success:
                    logger.error(f"Fallo al aplicar trigger must_be_covered_by para capa {layer.id}")
            else:
                logger.warning(f"No se puede aplicar trigger must_be_covered_by para capa {layer.id}: covered_by_layer no especificado")
        else:
            success = _remove_topology_trigger(layer, "must_be_covered_by")
            if not success:
                logger.warning(f"Fallo al eliminar trigger must_be_covered_by para capa {layer.id}")
        
        # MUST NOT OVERLAP WITH
        if topology_config.must_not_overlap_with:
            logger.info(f"Applying must_not_overlap_with rule for layer {layer.id}")
            if topology_config.overlap_layers:
                logger.info(f"Overlap layers configured: {topology_config.overlap_layers}")
                success = _apply_topology_trigger(layer, "must_not_overlap_with", overlap_layers=topology_config.overlap_layers)
                if not success:
                    logger.error(f"Fallo al aplicar trigger must_not_overlap_with para capa {layer.id}")
                else:
                    logger.info(f"Successfully applied must_not_overlap_with trigger for layer {layer.id}")
            else:
                logger.warning(f"No se puede aplicar trigger must_not_overlap_with para capa {layer.id}: overlap_layers no especificado")
        else:
            logger.info(f"Removing must_not_overlap_with rule for layer {layer.id}")
            success = _remove_topology_trigger(layer, "must_not_overlap_with")
            if not success:
                logger.warning(f"Fallo al eliminar trigger must_not_overlap_with para capa {layer.id}")
            else:
                logger.info(f"Successfully removed must_not_overlap_with trigger for layer {layer.id}")
        
        # MUST BE CONTIGUOUS
        if topology_config.must_be_contiguous:
            success = _apply_topology_trigger(layer, "must_be_contiguous", 
                                            contiguous_tolerance=topology_config.contiguous_tolerance)
            if not success:
                logger.error(f"Fallo al aplicar trigger must_be_contiguous para capa {layer.id}")
        else:
            success = _remove_topology_trigger(layer, "must_be_contiguous")
            if not success:
                logger.warning(f"Fallo al eliminar trigger must_be_contiguous para capa {layer.id}")
        
        # etc... más reglas en el futuro
        
        logger.info(f"Triggers topológicos actualizados para capa {layer.id}")
        
    except Exception as e:
        logger.error(f"Error aplicando triggers topológicos para capa {layer.id}: {str(e)}")


def _force_uninstall_layer_trigger(layer_trigger):
    """
    Fuerza la desinstalación de un LayerConnectionTrigger de la base de datos,
    ignorando la bandera is_installed. Útil para limpieza al eliminar capas.
    """
    try:
        return layer_trigger.force_uninstall()
    except Exception as e:
        logger.error(f"Error en _force_uninstall_layer_trigger: {e}")
        return False, str(e)


def _cleanup_layer_triggers(layer):
    """
    Limpia (desinstala y elimina) todos los LayerConnectionTrigger asociados a una capa.
    Llamar antes de eliminar la capa.
    Siempre intenta eliminar de la base de datos, ignorando la bandera is_installed.
    """
    try:
        layer_triggers = LayerConnectionTrigger.objects.filter(layer=layer)
        for lt in layer_triggers:
            try:
                # Forzar desinstalación del trigger de la base de datos
                # Ignoramos is_installed porque queremos asegurar que se elimine de la BD
                success, msg = _force_uninstall_layer_trigger(lt)
                if not success:
                    logger.warning(f"No se pudo desinstalar trigger {lt.trigger.name} de capa {layer.name}: {msg}")
                else:
                    logger.info(f"Trigger {lt.trigger.name} desinstalado de capa {layer.name}")
            except Exception as e:
                logger.error(f"Error desinstalando trigger {lt.trigger.name} de capa {layer.name}: {e}")
        
        # Los registros se eliminarán automáticamente por CASCADE al eliminar la layer
        logger.info(f"Triggers de conexión limpiados para capa {layer.name}")
        
    except Exception as e:
        logger.error(f"Error limpiando triggers de conexión para capa {layer.id}: {e}")


def _cleanup_layer_topology_triggers(layer):
    """
    Limpia (desinstala) todos los triggers topológicos de una capa.
    Llamar antes de eliminar la capa.
    """
    try:
        # Lista de todas las reglas topológicas posibles
        topology_rules = [
            "must_not_overlaps",
            "must_not_have_gaps",
            "must_be_covered_by",
            "must_not_overlap_with",
            "must_be_contiguous"
        ]
        
        for rule_type in topology_rules:
            try:
                success = _remove_topology_trigger(layer, rule_type)
                if success:
                    logger.info(f"Trigger topológico {rule_type} eliminado de capa {layer.name}")
            except Exception as e:
                # Ignorar errores individuales, algunos triggers pueden no existir
                logger.debug(f"Error eliminando trigger topológico {rule_type} de capa {layer.name}: {e}")
        
        logger.info(f"Triggers topológicos limpiados para capa {layer.name}")
        
    except Exception as e:
        logger.error(f"Error limpiando triggers topológicos para capa {layer.id}: {e}")


def _save_layer_topology_rules(request, layer):
    """
    Guarda las reglas topológicas desde request.POST (formulario) o request.body (JSON API)
    
    Args:
        request: HttpRequest
        layer: La instancia de Layer
    
    Solo los superusuarios pueden modificar reglas topológicas.
    """
    try:
        # Verificar que el usuario sea superusuario
        if not request.user.is_superuser:
            logger.warning(f"User {request.user.username} attempted to modify topology rules without superuser privileges")
            return None
        
        # Detectar automáticamente si los datos vienen del formulario o de la API JSON
        if 'topology_no_overlap' in request.POST:
            # Datos vienen del formulario (layer_config.html)
            data = {
                'no_overlap': request.POST.get('topology_no_overlap', 'false').lower() == 'true',
                'no_gaps': request.POST.get('topology_no_gaps', 'false').lower() == 'true',
                'must_be_covered_by': request.POST.get('topology_must_be_covered_by', 'false').lower() == 'true',
                'covered_by_layer': request.POST.get('topology_covered_by_layer', '').strip(),
                'must_not_overlap_with': request.POST.get('topology_must_not_overlap_with', 'false').lower() == 'true',
                'must_be_contiguous': request.POST.get('topology_must_be_contiguous', 'false').lower() == 'true',
                'contiguous_tolerance': float(request.POST.get('topology_contiguous_tolerance', '1.0'))
            }
            
            # Parsear overlap_layers de JSON
            overlap_layers_json = request.POST.get('topology_overlap_layers', '[]')
            logger.info(f"DEBUG Frontend overlap_layers_json: '{overlap_layers_json}'")
            try:
                data['overlap_layers'] = json.loads(overlap_layers_json)
                logger.info(f"DEBUG Frontend parsed overlap_layers: {data['overlap_layers']}")
            except json.JSONDecodeError:
                logger.error(f"DEBUG Frontend JSON decode error for: '{overlap_layers_json}'")
                data['overlap_layers'] = []
                
            # Para formularios, no lanzar excepción que interrumpa el guardado principal
            raise_exceptions = False
        else:
            # Datos vienen de la API JSON (request.body)
            try:
                data = json.loads(request.body)
                logger.info(f"DEBUG API JSON data: {data}")
                logger.info(f"DEBUG API overlap_layers: {data.get('overlap_layers', [])}")
            except json.JSONDecodeError:
                if hasattr(request, 'body') and request.body:
                    raise ValueError("Invalid JSON data in request body")
                else:
                    return  # No hay datos topológicos en el request
            
            # Para API, lanzar excepciones para dar feedback al frontend
            raise_exceptions = True
        
        # Extraer datos (normalizados)
        no_overlap = data.get('no_overlap', False)
        no_gaps = data.get('no_gaps', False)
        must_be_covered_by = data.get('must_be_covered_by', False)
        covered_by_layer = data.get('covered_by_layer') or ''
        covered_by_layer = covered_by_layer.strip() if isinstance(covered_by_layer, str) else ''
        must_not_overlap_with = data.get('must_not_overlap_with', False)
        overlap_layers = data.get('overlap_layers', [])
        must_be_contiguous = data.get('must_be_contiguous', False)
        contiguous_tolerance = float(data.get('contiguous_tolerance', 1.0))
        
        # Función auxiliar para convertir formato datastore:tabla a schema.tabla
        def convert_layer_format(layer_identifier):
            """
            Convierte de formato 'datastore:tabla' a 'schema.tabla'
            """
            logger.info(f"DEBUG convert_layer_format: Input = '{layer_identifier}'")
            
            if not layer_identifier or ':' not in layer_identifier:
                logger.info(f"DEBUG convert_layer_format: No conversion needed, returning = '{layer_identifier}'")
                return layer_identifier
            
            try:
                datastore_name, table_name = layer_identifier.split(':', 1)
                logger.info(f"DEBUG convert_layer_format: Split into datastore='{datastore_name}', table='{table_name}'")
                
                # Buscar el datastore para obtener el schema
                target_datastore = Datastore.objects.filter(name=datastore_name).first()
                logger.info(f"DEBUG convert_layer_format: Found datastore = {target_datastore}")
                
                if target_datastore:
                    params = json.loads(target_datastore.connection_params)
                    schema = params.get('schema', 'public')
                    result = f"{schema}.{table_name}"
                    logger.info(f"DEBUG convert_layer_format: Schema='{schema}', Final result = '{result}'")
                    return result
                else:
                    # Si no se encuentra el datastore, devolver el original
                    logger.warning(f"DEBUG convert_layer_format: Datastore '{datastore_name}' not found, returning original = '{layer_identifier}'")
                    return layer_identifier
            except Exception as e:
                logger.error(f"DEBUG convert_layer_format: Error convirtiendo formato de capa {layer_identifier}: {str(e)}")
                return layer_identifier
        
        # Preparar los datos limpios, convirtiendo a formato schema.tabla si es necesario
        covered_by_layer_clean = ''
        if must_be_covered_by and covered_by_layer:
            if '.' in covered_by_layer:
                # Ya está en formato schema.tabla
                covered_by_layer_clean = covered_by_layer
            elif ':' in covered_by_layer:
                # Convertir de datastore:tabla a schema.tabla
                covered_by_layer_clean = convert_layer_format(covered_by_layer)
            else:
                logger.warning(f"Invalid covered_by_layer format: {covered_by_layer}")
            if covered_by_layer_clean and not _topology_relation_parts(covered_by_layer_clean):
                logger.warning(f"covered_by_layer rechazada (se espera esquema.tabla): {covered_by_layer_clean!r}")
                if raise_exceptions:
                    raise ValueError("Invalid covered_by_layer: expected schema.table")
                covered_by_layer_clean = ''
        
        # Convertir cada capa en la lista de overlap_layers
        overlap_layers_clean = []
        if must_not_overlap_with and overlap_layers:
            logger.info(f"Processing overlap_layers for layer {layer.id}: {overlap_layers}")
            for layer_ref in overlap_layers:
                if isinstance(layer_ref, str):
                    if '.' in layer_ref:
                        # Ya está en formato schema.tabla
                        overlap_layers_clean.append(layer_ref)
                        logger.info(f"Added overlap layer (schema.tabla format): {layer_ref}")
                    elif ':' in layer_ref:
                        # Convertir de datastore:tabla a schema.tabla
                        converted = convert_layer_format(layer_ref)
                        if converted:
                            overlap_layers_clean.append(converted)
                            logger.info(f"Converted overlap layer from {layer_ref} to {converted}")
                        else:
                            logger.error(f"Failed to convert overlap layer format: {layer_ref}")
                    else:
                        logger.warning(f"Invalid overlap layer format: {layer_ref}")
                else:
                    logger.warning(f"Invalid overlap layer type: {type(layer_ref)}")
            invalid_overlap = [ref for ref in overlap_layers_clean if not _topology_relation_parts(ref)]
            if invalid_overlap:
                logger.warning(f"overlap_layers rechazadas (se espera esquema.tabla): {invalid_overlap!r}")
                if raise_exceptions:
                    raise ValueError("Invalid overlap_layers: expected schema.table")
                overlap_layers_clean = [ref for ref in overlap_layers_clean if ref not in invalid_overlap]
            logger.info(f"Final overlap_layers_clean for layer {layer.id}: {overlap_layers_clean}")
        
        # Crear o actualizar la configuración de topología
        topology_config, created = LayerTopologyConfiguration.objects.get_or_create(
            layer=layer,
            defaults={
                'no_overlap': no_overlap,
                'no_gaps': no_gaps,
                'must_be_covered_by': must_be_covered_by,
                'covered_by_layer': covered_by_layer_clean,
                'must_not_overlap_with': must_not_overlap_with,
                'overlap_layers': overlap_layers_clean,
                'must_be_contiguous': must_be_contiguous,
                'contiguous_tolerance': contiguous_tolerance
            }
        )
        
        if not created:
            # Actualizar configuración existente
            topology_config.no_overlap = no_overlap
            topology_config.no_gaps = no_gaps
            topology_config.must_be_covered_by = must_be_covered_by
            topology_config.covered_by_layer = covered_by_layer_clean
            topology_config.must_not_overlap_with = must_not_overlap_with
            topology_config.overlap_layers = overlap_layers_clean
            topology_config.must_be_contiguous = must_be_contiguous
            topology_config.contiguous_tolerance = contiguous_tolerance
            topology_config.save()
        
        logger.info(f"Topology rules saved for layer {layer.id}: {topology_config.get_active_rules_count()} active rules")
        
        # Aplicar o eliminar triggers topológicos según la configuración
        _apply_topology_triggers_for_layer(layer, topology_config)
        
        return topology_config
        
    except Exception as e:
        logger.error(f"Error saving topology rules for layer {layer.id}: {str(e)}")
        if raise_exceptions:
            raise
        # Para formularios, no lanzar excepción para no interrumpir el guardado principal




@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def layer_config(request, layer_id):
    redirect_to_layergroup = request.GET.get('redirect')
    layer = Layer.objects.get(id=int(layer_id))
    if not utils.can_manage_layer(request, layer):
        return forbidden_view(request)
    redirect_to_layergroup = request.GET.get('redirect')
    from_redirect = request.GET.get('from_redirect')
    project_id = request.GET.get('project_id')
    layergroup_id = request.GET.get('layergroup_id')

    if request.method == 'POST':
        dbi, src, schema = layer.get_db_connection()
        with dbi as c:
            is_view = c.is_view(schema, src)
        old_conf = ast.literal_eval(layer.conf) if layer.conf else {}

        conf = {
            "featuretype": old_conf.get('featuretype', {})
            }
        fields = []
        counter = int(request.POST.get('counter', 0))
        posted_field_names = {
            request.POST.get('field-name-' + str(i)) for i in range(1, counter + 1)
        } - {None, ''}

        existing_fields = {}
        if 'fields' in old_conf:
            for old_field in old_conf['fields']:
                existing_fields[old_field.get('name', '')] = old_field
        
        for i in range(1, counter+1):
            field = {}
            field['name'] = request.POST.get('field-name-' + str(i))
            if not field['name']:
                continue

            # Preservar gvsigol_type, type_params y field_format de la configuración anterior
            existing_field = existing_fields.get(field['name'], {})
            if existing_field:
                field['gvsigol_type'] = existing_field.get('gvsigol_type', '')
                field['type_params'] = existing_field.get('type_params', {})
                field['field_format'] = existing_field.get('field_format', {})
                # Metadatos de la calculadora de atributos y de unidades
                for key in _PRESERVED_FIELD_META:
                    if key in existing_field:
                        field[key] = existing_field[key]
            _apply_posted_field_unit(request.POST, i, field, posted_field_names)

            for id, language in LANGUAGES:
                posted_title = request.POST.get('field-title-' + id + '-' + str(i))
                if posted_title is not None:
                    posted_title = posted_title.strip()
                else:
                    posted_title = ''
                if not posted_title:
                    posted_title = utils.get_field_title_for_lang(
                        existing_field, id, field['name'])
                field['title-' + id] = posted_title or field['name']
            field['visible'] = False
            if 'field-visible-' + str(i) in request.POST:
                field['visible'] = True
            field['infovisible'] = False
            if 'field-infovisible-' + str(i) in request.POST:
                field['infovisible'] = True
            nullable = (request.POST.get('field-nullable-' + str(i), False) != False)
            _set_field_nullable(layer_id, field['name'], nullable)
            field['nullable'] = nullable
            if not nullable:
                field['mandatory'] = True
            else:
                field['mandatory'] = (request.POST.get('field-mandatory-' + str(i), False) != False)
            field['editable'] = False
            if not is_view and 'field-editable-' + str(i) in request.POST:
                field['editableactive'] = True
                field['editable'] = True
            for control_field in settings.CONTROL_FIELDS:
                if field['name'] == control_field['name']:
                    field['editableactive'] = control_field.get('editableactive', False)
                    field['editable'] = control_field.get('editable', False)
                    field['visible'] = control_field.get('visible', field['visible'])
                    field['infovisible'] = control_field.get(
                        'infovisible', control_field.get('visible', field['infovisible']))
                    field['visibleactive'] = control_field.get('visibleactive', True)
                    field['infovisibleactive'] = control_field.get('infovisibleactive', True)
                    field['mandatory'] = control_field.get('mandatory', field['mandatory'])
                    field['nullable'] = control_field.get('nullable', field['nullable'])
                if  Trigger.objects.filter(layer=layer, field=field['name']).exists():
                    field['editableactive'] = False
                    field['editable'] = False
            fields.append(field)
        conf['fields'] = fields
        try:
            form_groups = json.loads(request.POST.get('form_groups', []))
        except:
            form_groups = None
        form_groups = _parse_form_groups(form_groups, fields)
        conf['form_groups'] = form_groups
        layer.conf = conf
        layer.save()

        # Guardar reglas topológicas si se han enviado
        _save_layer_topology_rules(request, layer)

        if from_redirect:
            query_string = '?redirect=' + from_redirect
        else:
            query_string = ''
        if redirect_to_layergroup:
            layergroup_id = layer.layer_group.id
            if project_id:
                return HttpResponseRedirect(reverse('layergroup_update_with_project', kwargs={'lgid': layergroup_id, 'project_id': project_id}) + query_string)
            else:
                return HttpResponseRedirect(reverse('layergroup_update', kwargs={'lgid': layergroup_id}) + query_string)
        else:
            return redirect('layer_list')
    else:
        available_languages = []
        for lang_id, _ in LANGUAGES:
            available_languages.append(lang_id)
        try:
            dbi, src, schema = layer.get_db_connection()
            with dbi as c:
                is_view = c.is_view(schema, src)
        except:
            logger.exception('Error checking layer is_view')
            is_view = False
        try:
            gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
            expose_pks = gs.datastore_check_exposed_pks(layer.datastore)
            lyr_conf = layer.get_config_manager()
            fields = lyr_conf.get_field_viewconf(include_pks=expose_pks)
            for f in fields:
                f['is_numeric'] = _is_numeric_field_type(f.get('db_type') or f.get('type'))
            form_groups = _parse_form_groups(lyr_conf._conf.get('form_groups', []), fields)
        except:
            logger.exception("Retrieving fields")
            fields = []
            form_groups = []
            is_view = []
        enums = Enumeration.objects.all()
        procedures = []
        disabled_procedures = core_utils.get_setting('GVSIGOL_DISABLED_PROCEDURES', [])
        # gol_area_m2 ahora se gestiona desde ConnectionTrigger calc_area_native
        disabled_procedures = list(disabled_procedures) + ['public.gol_area_m2(text)']
        for procedure in TriggerProcedure.objects.all():
            if not procedure.signature in disabled_procedures:
                procedures.append(procedure)
        
        # Obtener triggers de conexión disponibles para esta capa
        connection_triggers = []
        layer_connection_triggers = []
        
        if layer.datastore and layer.datastore.connection:
            connection = layer.datastore.connection
            datastore_schema = layer.datastore.get_schema_name()
            ConnectionTrigger.ensure_history_trigger(connection, request.user.username)
            
            # Obtener todos los triggers de la conexión
            available_triggers = ConnectionTrigger.objects.filter(
                connection=connection
            )
            # Filtrar por scope: global o que incluya el esquema del datastore
            # Y por permisos: el usuario debe poder usar el trigger
            for trigger in available_triggers:
                # Verificar permisos
                if not trigger.can_use(request.user):
                    continue
                    
                if trigger.scope == 'global':
                    connection_triggers.append(trigger)
                elif trigger.scope == 'schemas':
                    trigger_schemas = trigger.get_schemas_list()
                    if datastore_schema in trigger_schemas:
                        connection_triggers.append(trigger)
            
            # Obtener triggers ya asignados a esta capa
            # Añadir información de si el usuario puede gestionar cada trigger
            layer_connection_triggers_raw = LayerConnectionTrigger.objects.filter(layer=layer)
            layer_connection_triggers = []
            for lt in layer_connection_triggers_raw:
                lt.can_manage = lt.trigger.can_use(request.user)
                lt.history_stats = None
                if lt.trigger.is_history and lt.history_table:
                    try:
                        from gvsigol_services import layer_history
                        lt.history_stats = layer_history.history_stats(lt)
                    except Exception:
                        logger.exception("Error reading layer history stats")
                layer_connection_triggers.append(lt)
        
        # Obtener campos ya usados por triggers calculados (para filtrar en el selector)
        calculated_fields_used = list(
            LayerConnectionTrigger.objects.filter(
                layer=layer,
                trigger__is_calculated_field=True,
                field_name__isnull=False
            ).exclude(field_name='').values_list('field_name', flat=True)
        )
        
        data = {
            'layer': layer,
            'layer_id': layer.id,
            'fields': fields,
            'fields_json': json.dumps(fields),
            'form_groups': form_groups,
            'available_languages': LANGUAGES,
            'available_languages_array': available_languages,
            'enumerations': enums,
            'procedures':  procedures,
            'is_view': is_view,
            'redirect_to_layergroup': redirect_to_layergroup,
            'layergroup_id': layergroup_id,
            'project_id': project_id,
            'from_redirect': from_redirect,
            'connection_triggers': connection_triggers,
            'layer_connection_triggers': layer_connection_triggers,
            'calculated_fields_used': json.dumps(calculated_fields_used),
            'unit_options': unit_catalog.list_units(),
            'unit_columns': [f['name'] for f in fields if not f.get('is_numeric')],
            'unit_fields_count': len([f for f in fields if f.get('is_numeric')]),
            # Asistente de IA para los títulos (lo aporta un plugin; None = sin botón)
            'ai_field_titles': ai_assist.get(ai_assist.FIELD_TITLES, request, layer),
        }
        return render(request, 'layer_config.html', data)

_PRESERVED_FIELD_META = (
    'unit', 'dimension', 'unit_field',
    'calculated_formula', 'calculated_sources', 'calculated_base',
)

_NUMERIC_DB_TYPES = (
    'integer', 'bigint', 'smallint', 'bigserial', 'serial', 'smallserial',
    'double precision', 'float', 'real', 'decimal', 'double', 'numeric',
)


def _is_numeric_field_type(field_type):
    return (field_type or '').lower().split('(')[0].strip() in _NUMERIC_DB_TYPES


def _apply_posted_field_unit(post, index, field, column_names):
    """
    Unit of a numeric field from the "Units" tab: a catalogue unit or a column
    of the table holding it. Fields without the inputs keep what they had.
    """
    unit_key = 'field-unit-' + str(index)
    unit_field_key = 'field-unit-field-' + str(index)
    if unit_key not in post and unit_field_key not in post:
        return
    for key in ('unit', 'dimension', 'unit_field'):
        field.pop(key, None)
    unit_field = (post.get(unit_field_key) or '').strip()
    if unit_field and unit_field in column_names and unit_field != field['name']:
        field['unit_field'] = unit_field
        return
    code = unit_catalog.find_unit_code(post.get(unit_key))
    if code:
        field['unit'] = code
        field['dimension'] = unit_catalog.get_unit(code)['dimension']


def _set_field_nullable(layer_id, field_name, nullable):
    """
    Sets a column to NULL or NOT NULL constraint depending on
    "mandatory" parameter. "Mandatory" should be True to set a column
    to NOT NULL and False otherwise
    """
    i, layername, dsname = utils.get_db_connect_from_layer(layer_id)
    try:
        with i as con: # autoclose connection
            con.set_field_nullable(dsname, layername, field_name, nullable)
    except Exception as e:
        logger.error(f"Error setting field {field_name} nullable to {nullable}: {str(e)}")
        return False
    return True

@login_required()
@require_http_methods(["POST"])
@staff_required
def check_nullable(request):
    layer_id = request.POST['layer_id']
    field_name = request.POST['field_name']
    if not utils.can_manage_layer(request, int(layer_id)):
        return JsonResponse({"response": "Error: not allowed"}, status=403)
    i, layername, dsname = utils.get_db_connect_from_layer(layer_id)
    hasnullvalues = i.check_has_null_values(dsname, layername, field_name)
    if(hasnullvalues):
        return utils.get_exception(405, 'The field has null values')
    return HttpResponse('{"response": "ok"}', content_type='application/json')


@login_required()
@require_http_methods(["POST"])
@staff_required
def convert_to_enumerate(request):
    try:
        field = request.POST['field']
        enum_id = request.POST['enum_id']
        layer_name = request.POST['layer_name']
        layer_id = request.POST['layer_id']
        autogen = False if request.POST['autogen'] == 'False' else True
    except Exception:
        return utils.get_exception(400, 'Error in the input params')
    confirm_type_change = request.POST.get('confirm_type_change', 'False') == 'True'
    usr = request.user

    layer = Layer.objects.get(id=layer_id)
    if not utils.can_manage_layer(request, layer):
        return HttpResponseForbidden('{"response": "error"}', content_type='application/json')

    existing_lfe = LayerFieldEnumeration.objects.filter(layer=layer, field=field).first()

    type_changed = False
    try:
        i, table, schema = utils.get_db_connect_from_layer(layer_id)
        with i as con:
            table_info = con.get_table_info(table, schema=schema)
            col_info = table_info.get_column_info(field)
            if col_info and utils.is_numeric_field_type(col_info.get('type')):
                if con.is_view(schema, table) or con.is_materialized_view(schema, table):
                    return utils.get_exception(
                        400,
                        _('Cannot convert a numeric column to text on a SQL view. '
                          'Change the type on the base table first.')
                    )
                if not confirm_type_change:
                    return utils.get_exception(
                        409,
                        _('Converting a numeric field to enumeration will change the '
                          'database column type to text. Confirm to continue.')
                    )
                try:
                    con.alter_column_to_text(schema, table, field)
                    type_changed = True
                except Exception as e:
                    logger.exception('Error converting numeric field to text before enumeration')
                    return utils.get_exception(
                        400,
                        _('Error converting field to text: {0}').format(str(e))
                    )
    except Exception:
        logger.exception('Error checking field type before converting to enumeration')
        return utils.get_exception(
            400,
            _('Error checking field type before converting to enumeration')
        )

    if autogen:
        params = json.loads(layer.datastore.connection_params)
        con = Introspect(database=params['database'], host=params['host'], port=params['port'], user=params['user'], password=params['passwd'])
        schema = params.get('schema', 'public')
        query = sql.SQL("SELECT {field} FROM {schema}.{table} GROUP BY {field}").format(
            field=sql.Identifier(field),
            schema=sql.Identifier(schema),
            table=sql.Identifier(layer_name))
        con.cursor.execute(query, [])
        rows = con.cursor.fetchall()
        enum_table = Enumeration()
        enum_table.name =  layer_name + "_" + field
        enum_table.title = re.sub(r'\w+', lambda m:m.group(0).capitalize(), layer_name) + " " + re.sub(r'\w+', lambda m:m.group(0).capitalize(), field)
        enum_table.created_by = usr
        enum_table.save()
        enum_id = enum_table.id

        i = 0
        for row in rows:
            if(row[0] is not None and row[0] != ''):
                try:
                    item = EnumerationItem()
                    item.name = row[0]
                    item.selected = False
                    item.order = i
                    i = i + 1
                    item.enumeration_id = enum_id
                    item.save()
                except Exception:
                    #Si da un error insertando no se inserta ese elemento pero no se bloquea.
                    #Siempre los pueden añadir a mano si falta alguno
                    pass
        con.close()

    if enum_id == None:
        return utils.get_exception(400, 'We cannot find a enumerated with this name')

    if existing_lfe:
        # Re-apply: allow changing enumeration and/or migrating numeric→text.
        existing_lfe.enumeration_id = enum_id
        existing_lfe.multiple = False
        existing_lfe.save()
    else:
        field_enum = LayerFieldEnumeration()
        field_enum.layer = layer
        field_enum.field = field
        field_enum.enumeration_id = enum_id
        field_enum.multiple = False
        field_enum.save()

    try:
        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        expose_pks = gs.datastore_check_exposed_pks(layer.datastore)
        gs.reload_featuretype(layer, attributes=True, nativeBoundingBox=False, latLonBoundingBox=False)
        gs.reload_nodes()
        layer.get_config_manager().refresh_field_conf(include_pks=expose_pks)
        layer.save()
    except Exception:
        logger.exception('Error refreshing layer after convert_to_enumerate')

    return HttpResponse(
        json.dumps({
            'response': 'ok',
            'type_changed': type_changed,
            'updated_existing': existing_lfe is not None,
        }),
        content_type='application/json'
    )

@require_http_methods(["POST"])
@csrf_exempt
@public_api_throttle()
def layers_get_temporal_properties(request):
    try:
        #layer = Layer.objects.get(pk=layer_id)
        layers = []
        if 'layers' in request.POST:
            layers = json.loads(request.POST['layers'])
        methodx = ''
        if 'methodx' in request.POST:
            methodx = request.POST['methodx']

        min_value = ''
        max_value = ''
        list_values = []
        temporal_defs = []
        mosaic_values = {}
        for layer_id in layers:
            layer = Layer.objects.get(id=layer_id)
            params = json.loads(layer.datastore.connection_params)
            if layer.datastore.type == 'c_ImageMosaic':
                host = MOSAIC_DB['host']
                port = MOSAIC_DB['port']
                dbname = MOSAIC_DB['database']
                user = MOSAIC_DB['user']
                passwd = MOSAIC_DB['passwd']
                schema = 'imagemosaic'
                i = Introspect(database=dbname, host=host, port=port, user=user, password=passwd)
                temporal_defs = i.get_mosaic_temporal_info(layer.name, schema, layer.time_default_value_mode, layer.time_default_value)
                i.close()

            else:
                host = params['host']
                port = params['port']
                dbname = params['database']
                user = params['user']
                passwd = params['passwd']
                schema = params.get('schema', 'public')
                i = Introspect(database=dbname, host=host, port=port, user=user, password=passwd)
                temporal_defs = i.get_temporal_info(layer.name, schema, layer.time_enabled_field, layer.time_enabled_endfield, layer.time_default_value_mode, layer.time_default_value)
                i.close()

            if temporal_defs.__len__() > 0 and temporal_defs[0]['min_value'] != '' and temporal_defs[0]['max_value'] != '':
                aux_min_value = datetime.strptime(temporal_defs[0]['min_value'], '%Y-%m-%d %H:%M:%S')
                if min_value == '' or datetime.strptime(min_value, '%Y-%m-%d %H:%M:%S') > aux_min_value:
                    min_value = temporal_defs[0]['min_value']
                aux_max_value = datetime.strptime(temporal_defs[0]['max_value'], '%Y-%m-%d %H:%M:%S')
                if max_value == '' or datetime.strptime(max_value, '%Y-%m-%d %H:%M:%S') < aux_max_value:
                    max_value = temporal_defs[0]['max_value']
                #list_values = list_values + temporal_defs['list_values']
                if 'values' in temporal_defs[0] and temporal_defs[0]['values']:
                    mosaic_values[layer.name] = temporal_defs[0]['values']


        response = '{"response": "ok", "min_value": "'+str(min_value)+'", "max_value": "'+str(max_value)+'", "list_values": "'+str(list_values)+'", "mosaic_values": "'+json.dumps(mosaic_values).replace("\"", "'")+'"}'
        return HttpResponse(response, content_type='application/json')


    except Exception as e:
        return HttpResponseNotFound('<h1>Temporal properties not found </h1>')

@require_POST
@staff_required
def layer_boundingbox_from_data(request):
    try:
        ws_name = request.POST['workspace']
        layer_name = request.POST['layer']
        if ":" in layer_name:
            layer_name = layer_name.split(":")[1]
        layer = Layer.objects.get(external=False, name=layer_name, datastore__workspace__name=ws_name)
        if not utils.can_write_layer(request, layer):
            return HttpResponseNotFound("<h1>Permission denied to modify layer: {0}</h1>".format(layer.id))
        tasks.refresh_layer_info.apply_async(args=[layer.id])
        return HttpResponse('{"response": "ok"}', content_type='application/json')
    except Layer.DoesNotExist:
        return HttpResponseNotFound('<h1>Layer not found: {0}</h1>'.format(layer.id))
    except Exception as e:
        logger.exception('Error')
        return HttpResponseNotFound('<h1>Layer not found: {0}</h1>'.format(layer.id))

def _layer_cache_clear(layer_id):
    layer = Layer.objects.get(id=int(layer_id))
    layer_group = LayerGroup.objects.get(id=layer.layer_group_id)

    if layer.external:
        if layer.type != 'WMS':
            return
        gs = geographic_servers.get_instance().get_server_by_id(layer_group.server_id)
        gs.clearCache(None, layer)
        gs.reload_nodes()
        if Layer.objects.filter(layer_group_id=layer_group.id, external=False).exists():
            gs.createOrUpdateGeoserverLayerGroup(layer_group)
            gs.clearLayerGroupCache(layer_group.name)
        return

    datastore = Datastore.objects.get(id=layer.datastore.id)
    workspace = Workspace.objects.get(id=datastore.workspace_id)
    gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
    gs.clearCache(workspace.name, layer)
    gs.reload_nodes()

    gs.updateBoundingBoxFromData(layer)
    gs.clearCache(workspace.name, layer)
    gs.updateThumbnail(layer, 'update')

    gs.createOrUpdateGeoserverLayerGroup(layer_group)
    gs.clearLayerGroupCache(layer_group.name)

@login_required()
@require_POST
@staff_required
def layer_cache_clear(request, layer_id):
    try:
        layer = Layer.objects.get(id=int(layer_id))
        if not utils.can_manage_layer(request, layer):
            return HttpResponseForbidden('{"response": "error"}', content_type='application/json')
        layer_group = LayerGroup.objects.get(id=layer.layer_group.id)
        server = Server.objects.get(id=layer_group.server_id)
        gs = geographic_servers.get_instance().get_server_by_id(server.id)
        if not layer.external or layer.type == 'WMS':
            _layer_cache_clear(layer_id)
            gs.reload_nodes()
            return HttpResponse('{"response": "ok"}', content_type='application/json')
    except Exception as e:
        error_message = gettext_lazy('Error clearing cache. Cause: {cause}.').format(cause=str(e))
    else:
        error_message = gettext_lazy('Not supported.')
    return JsonResponse({"response": "error", "cause": error_message}, status=400)

@login_required()
@require_POST
@staff_required
def layergroup_cache_clear(request, layergroup_id):
    try:
        layergroup = LayerGroup.objects.get(id=int(layergroup_id))
        if not utils.can_manage_layergroup(request.user, layergroup):
            return forbidden_view(request)
        layer_group_cache_clear(layergroup)
        return redirect('layergroup_list')
    except Exception as e:
        error_message = gettext_lazy('Error clearing cache. Cause: {cause}.').format(cause=str(e))
    return JsonResponse({"response": "error", "cause": error_message}, status=400)

def layer_group_cache_clear(layergroup):
    last = None
    layers = Layer.objects.filter(layer_group_id=int(layergroup.id)).filter(
        Q(external=False) | Q(external=True, type='WMS')
    )
    for layer in layers:
        _layer_cache_clear(layer.id)
        last = layer

    if last:
        gs = geographic_servers.get_instance().get_server_by_id(layergroup.server_id)
        # rest_geoserver.create_or_update_gs_layer_group omits external layers.
        # group may not exist if layer group only has external layers.
        if Layer.objects.filter(layer_group_id=layergroup.id, external=False).exists():
            gs.deleteGeoserverLayerGroup(layergroup)
            gs.createOrUpdateGeoserverLayerGroup(layergroup)
            gs.clearLayerGroupCache(layergroup.name)
        gs.reload_nodes()


@login_required()
@staff_required
def layergroup_list(request):
    project_id = request.GET.get('project_id')
    if project_id:
        try:
            project_id = int(project_id)
        except (TypeError, ValueError):
            return not_found_view(request)
        project = get_object_or_404(Project, id=project_id)
        if not project.can_manage(request):
            return forbidden_view(request)
        layergroups_qs = LayerGroup.objects.filter(
            projectlayergroup__project_id=project_id
        ).exclude(name='__default__')
    else:
        project_id = None
        layergroups_qs = utils.get_user_layergroups(request, permissions=LayerGroupRole.PERM_MANAGE)
    
    # Aplicar búsqueda si se proporciona el parámetro 'search'
    search_query = request.GET.get('search', '').strip()
    if search_query:
        layergroups_qs = layergroups_qs.filter(
            Q(name__icontains=search_query) |
            Q(title__icontains=search_query)
        )
    
    layergroups_qs = layergroups_qs.order_by('id').distinct()
    
    # Paginar antes de construir dicts
    page_layergroups, page_ctx = paginate(
        request,
        layergroups_qs,
        default_page_size=10,
        max_page_size=200,
        page_param="page",
        page_size_param="page_size",
    )
    
    # ---- Evitar N+1: traer ProjectLayerGroup y Server solo para los layer_group de ESTA página
    lg_ids = [lg.id for lg in page_layergroups if lg.name != '__default__']
    server_ids = [lg.server_id for lg in page_layergroups if lg.server_id and lg.name != '__default__']
    projects_by_lg = defaultdict(list)
    servers_by_id = {}
    
    # Obtener todos los servers necesarios de una vez
    if server_ids:
        servers = Server.objects.filter(id__in=server_ids)
        servers_by_id = {s.id: s for s in servers}
    
    # Obtener todos los ProjectLayerGroup necesarios de una vez
    if lg_ids:
        plgs = (
            ProjectLayerGroup.objects
            .filter(layer_group_id__in=lg_ids)
            .select_related("project")
        )
        for plg in plgs:
            projects_by_lg[plg.layer_group_id].append(plg.project.name)

    if request.user.is_superuser or not project_id:
        manageable_ids = None
    else:
        manageable_ids = set(
            utils.get_user_layergroups(request, permissions=LayerGroupRole.PERM_MANAGE)
            .filter(id__in=lg_ids)
            .values_list('id', flat=True)
        )
    
    layergroups = []
    for lg in page_layergroups:
        if lg.name != '__default__':
            layergroup = {}
            layergroup['id'] = lg.id
            layergroup['name'] = lg.name
            layergroup['title'] = lg.title
            layergroup['cached'] = lg.cached
            layergroup['projects'] = '; '.join(projects_by_lg.get(lg.id, []))
            # Obtener server desde el diccionario cacheado
            server = servers_by_id.get(lg.server_id) if lg.server_id else None
            layergroup['server'] = server.title if server else ''
            layergroup['can_manage'] = 'true' if manageable_ids is None or lg.id in manageable_ids else 'false'
            layergroups.append(layergroup)

    response = {
        'layergroups': layergroups,
        'project_id': project_id,
        'request': request,
        'search_query': search_query,
        **page_ctx,  # Agrega paginator/page_obj/page_size/etc al template
    }
    return render(request, 'layergroup_list.html', response)



@login_required()
@staff_required
def layergroup_add(request):
    return layergroup_add_with_project(request, None)


@login_required()
@staff_required
def layergroup_add_with_project(request, project_id):
    redirect_var = request.GET.get('redirect')
    from_redirect = request.GET.get('from_redirect')
    if redirect_var == 'project-layergroup-list':
        back_url = reverse('layergroup_list') + "?project_id=" + str(project_id)
    elif redirect_var == 'project-update':
        back_url = reverse('project_update', args=[project_id])
    else:
        back_url = reverse('layergroup_list')

    if request.method == 'POST':
        name = request.POST.get('layergroup_name')
        title = request.POST.get('layergroup_title')
        server_id = request.POST.get('layergroup_server_id')
        from_page = request.GET.get('from')

        cached = False
        if 'cached' in request.POST:
            cached = True

        visible = False
        if 'visible' in request.POST:
            visible = True

        assigned_includeinprojects_roles = []
        assigned_manage_roles = []
        for key in request.POST:
            if 'includeinprojects-userrole-' in key:
                assigned_includeinprojects_roles.append(key[len('includeinprojects-userrole-'):])
            elif 'manage-userrole-' in key:
                assigned_manage_roles.append(key[len('manage-userrole-'):])
        roles = utils.get_layergroup_checked_roles_from_user_input(assigned_includeinprojects_roles, assigned_manage_roles)

        if not name:
            message = _('You must enter a name for layer group')
            response = {'message': message, 'servers': list(Server.objects.values()), 'project_id': project_id, 'roles': roles, 'workspaces': list(Workspace.objects.values()), 'back_url': back_url}
            if from_redirect:
                response['redirect'] = from_redirect
            elif redirect_var:
                response['redirect'] = redirect_var
            return render(request, 'layergroup_add.html', response)

        name = name + '_' + ascii_norm_username(request.user.username)
        if _valid_name_regex.search(name) == None:
            message = _("Invalid layer group name: '{value}'. Identifiers must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers").format(value=name)
            response = {'message': message, 'servers': list(Server.objects.values()), 'project_id': project_id, 'roles': roles, 'workspaces': list(Workspace.objects.values()), 'back_url': back_url}
            if from_redirect:
                response['redirect'] = from_redirect
            elif redirect_var:
                response['redirect'] = redirect_var
            return render(request, 'layergroup_add.html', response)

        if LayerGroup.objects.filter(name=name).exists():
            message = _('Layer group name already exists')
            response = {'message': message, 'servers': list(Server.objects.values()), 'project_id': project_id, 'roles': roles, 'workspaces': list(Workspace.objects.values()), 'back_url': back_url}
            if from_redirect:
                response['redirect'] = from_redirect
            elif redirect_var:
                response['redirect'] = redirect_var
            return render(request, 'layergroup_add.html', response)

        layergroup = LayerGroup(
            server_id = server_id,
            name = name,
            title = title,
            cached = cached,
            visible = visible,
            created_by = request.user.username
        )
        layergroup.save()
        utils.set_layergroup_permissions(layergroup, assigned_includeinprojects_roles, assigned_manage_roles)

        if project_id and project_id != '':
            project = Project.objects.get(id=int(project_id))
            project_layergroup = ProjectLayerGroup(
                project = project,
                layer_group = layergroup
            )
            project_layergroup.save()

            assigned_layergroups = []
            prj_lyrgroups = ProjectLayerGroup.objects.filter(project_id=project.id)
            for prj_lyrgroup in prj_lyrgroups:
                assigned_layergroups.append(prj_lyrgroup.layer_group.id)

            toc_structure = core_utils.get_json_toc(assigned_layergroups)
            project.toc_order = toc_structure
            project.save()


        if redirect_var == 'project-layergroup-list':
            url = reverse('layergroup_list') + "?project_id=" + str(project_id)
            return redirect(url)
        if redirect_var == 'project-update':
            return redirect('project_update', pid=project_id)
        query_string = "?redirect=grouplayer-redirect"
        if from_redirect:
            query_string = query_string + "&from_redirect=" + from_redirect
        if project_id:
            query_string = query_string + "&project_id=" + str(project_id)
        if redirect_var == 'create-layer':
            return HttpResponseRedirect(reverse('layer_create_with_group', kwargs={'layergroup_id': layergroup.id})+query_string)
        if redirect_var == 'import-layer':
            return HttpResponseRedirect(reverse('layer_add_with_group', kwargs={'layergroup_id': layergroup.id})+query_string)
        return redirect('layergroup_list')
    else:
        roles = utils.get_all_user_roles_checked_by_layergroup(None, get_primary_user_role(request))
        response = {
            'servers': list(Server.objects.values()),
            'roles': roles,
            'project_id': project_id,
            'back_url': back_url
        }
        if redirect_var:
            response['redirect'] = redirect_var
        return render(request, 'layergroup_add.html', response)

def layergroup_mapserver_toc(group, toc_string):
    if not toc_string:
        return
    layer_ids = toc_string.split(',')
    layer_ids = layer_ids[::-1]
    layers_dict = {}
    last = None
    i=0
    for layer_id in layer_ids:
        try:
            layer = Layer.objects.get(id=int(layer_id))
            layer_json = {
                'name': layer.name,
                'title': layer.title,
                'order': 1000+i
            }
            layer.order = i
            layer.save()
            i = i + 1

            if not layer.external:
                layers_dict[layer.name] = layer_json
                last = layer
        except:
            logger.exception("Getting layer to update layer group order")

    if len(layers_dict)> 0:
        if last.datastore_id is None:
            raise Exception("Layer '%s' (id=%s) is not external but has no datastore" % (last.name, last.id))
        toc_object = {
            'name': group.name,
            'title': group.title,
            'order': 1000,
            'layers': layers_dict

        }

        toc={}
        toc[group.name] = toc_object
        gs = geographic_servers.get_instance().get_server_by_id(last.datastore.workspace.server.id)
        if gs is None:
            raise Exception("Geographic server %s not found for layer '%s'" % (last.datastore.workspace.server_id, last.name))
        gs.createOrUpdateSortedGeoserverLayerGroup(toc)
        gs.set_gwclayer_dynamic_subsets(None, group.name)
        gs.reload_nodes()

def _layergroup_update(request, lgid, project_id):
    redirect_var = request.GET.get('redirect')
    from_redirect_var = request.GET.get('from_redirect')
    if redirect_var == 'project-layergroup-list':
        back_url = reverse('layergroup_list') + "?project_id=" + str(project_id)
    else:
        back_url = reverse('layergroup_list')
    if request.method == 'POST':
        name = request.POST.get('layergroup_name')
        title = request.POST.get('layergroup_title')
        toc = request.POST.get('toc')
        layergroup = LayerGroup.objects.get(id=int(lgid))
        if not utils.can_manage_layergroup(request.user, layergroup):
            return forbidden_view(request)

        assigned_includeinprojects_roles = []
        assigned_manage_roles = []
        for key in request.POST:
            if 'includeinprojects-userrole-' in key:
                assigned_includeinprojects_roles.append(key[len('includeinprojects-userrole-'):])
            elif 'manage-userrole-' in key:
                assigned_manage_roles.append(key[len('manage-userrole-'):])
        roles = utils.get_layergroup_checked_roles_from_user_input(assigned_includeinprojects_roles, assigned_manage_roles)

        cached = False
        if 'cached' in request.POST:
            cached = True

        visible = False
        if 'visible' in request.POST:
            visible = True

        if layergroup.name != name: # name changed
            layers = Layer.objects.filter(layer_group_id=layergroup.id)
            if LayerGroup.objects.filter(name=name).exists():
                message = _('Layer group name already exists')
                return render(request, 'layergroup_update.html', {'message': message, 'layergroup': layergroup, 'layers': layers, 'roles': roles, 'workspaces': list(Workspace.objects.values()),'servers': list(Server.objects.values()), 'project_id': project_id, 'redirect': redirect_var, 'back_url': back_url})

            if _valid_name_regex.search(name) == None:
                message = _("Invalid layer group name: '{value}'. Identifiers must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers").format(value=name)
                return render(request, 'layergroup_update.html', {'message': message, 'layergroup': layergroup, 'layers': layers, 'roles': roles, 'workspaces': list(Workspace.objects.values()),'servers': list(Server.objects.values()), 'project_id': project_id, 'redirect': redirect_var, 'back_url': back_url})

        old_name = layergroup.name
        layergroup.name = name
        layergroup.title = title
        layergroup.cached = cached
        layergroup.visible = visible
        layergroup.save()
        utils.set_layergroup_permissions(layergroup, assigned_includeinprojects_roles, assigned_manage_roles)
        layergroup_mapserver_toc(layergroup, toc)
        core_utils.toc_update_layer_group(layergroup, old_name, name, title)
        layer_group_cache_clear(layergroup)

        if redirect_var == 'project-layergroup-list':
            url = reverse('layergroup_list') + "?project_id=" + str(project_id)
            return redirect(url)
        if redirect_var == 'project-update':
            url = reverse('project_update', kwargs={'pid': project_id})
            return redirect(url)

        query_string = "?redirect=grouplayer-redirect"
        if from_redirect_var:
            query_string = query_string + "&from_redirect=" + from_redirect_var
        if project_id:
            query_string = query_string + "&project_id=" + str(project_id)
        if redirect_var == 'create-layer':
            return HttpResponseRedirect(reverse('layer_create_with_group', kwargs={'layergroup_id': layergroup.id})+query_string)
        if redirect_var == 'import-layer':
            return HttpResponseRedirect(reverse('layer_add_with_group', kwargs={'layergroup_id': layergroup.id})+query_string)
        return redirect('layergroup_list')
    else:
        layergroup = LayerGroup.objects.get(id=int(lgid))
        if not utils.can_manage_layergroup(request.user, layergroup):
            return forbidden_view(request)
        layers = []
        for layer in  Layer.objects.filter(layer_group_id=layergroup.id).order_by('-order', '-id'):
            lyr_def = {
                'id': layer.id,
                'name': layer.name,
                'fqn': layer.full_qualified_name,
                'title': layer.title,
                'type': layer.type,
                'order': layer.order,
                'external': layer.external,
                'cached': layer.cached,
                'can_manage': utils.can_manage_layer(request, layer)
            }
            layers.append(lyr_def)
        roles = utils.get_all_user_roles_checked_by_layergroup(layergroup, get_primary_user_role(request))

        response = {
            'lgid': lgid,
            'layergroup': layergroup,
            'layers': layers,
            'roles': roles,
            'workspaces': list(Workspace.objects.values()),
            'servers': list(Server.objects.values()),
            'project_id': project_id,
            'redirect': redirect_var,
            'back_url': back_url
        }

        return render(request, 'layergroup_update.html', response)


@login_required()
@staff_required
def layergroup_update(request, lgid):
    return _layergroup_update(request, lgid, None)

@login_required()
@staff_required
def layergroup_update_with_project(request, lgid, project_id):
    return _layergroup_update(request, lgid, project_id)

@login_required()
@staff_required
def layergroup_delete(request, lgid):
    if request.method == 'POST':
        layergroup = LayerGroup.objects.get(id=int(lgid))
        if not utils.can_manage_layergroup(request.user, layergroup):
            return HttpResponseForbidden('{"deleted": false}', content_type='application/json')
        server = Server.objects.get(id=layergroup.server_id)
        layers = Layer.objects.filter(layer_group_id=layergroup.id)
        projects_by_layergroup = ProjectLayerGroup.objects.filter(layer_group_id=layergroup.id)

        for p in projects_by_layergroup:
            p.project.toc_order = core_utils.toc_remove_layergroups(p.project.toc_order, [layergroup.id])
            p.project.save()

        for layer in layers:
            default_layer_group = LayerGroup.objects.get(name__exact='__default__')
            layer.layer_group = default_layer_group
            layer.save()

        gs = geographic_servers.get_instance().get_server_by_id(server.id)
        try:
            gs.deleteGeoserverLayerGroup(layergroup)
            gs.setDataRules()
            gs.reload_nodes()

        except Exception: # ignore Geoserver failures because the group may only exist in gvsigol
            logger.exception("Error deleting layer group")
        layergroup.delete()

        response = {
            'deleted': True
        }
        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')


@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def layer_create(request):
    return layer_create_with_group(request, None)


@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def layer_create_with_group(request, layergroup_id):
    redirect_to_layergroup = request.GET.get('redirect')
    from_redirect = request.GET.get('from_redirect')
    project_id = request.GET.get('project_id')
    layer_type = "gs_vector_layer"

    if redirect_to_layergroup:
        if from_redirect:
            query_string = '?redirect=' + from_redirect
        else:
            query_string = ''
        if project_id:
            back_url = reverse('layergroup_update_with_project', kwargs={'lgid': layergroup_id, 'project_id': project_id}) + query_string
        else:
            back_url = reverse('layergroup_update', kwargs={'lgid': layergroup_id}) + query_string
    else:
        back_url = reverse('layer_list')


    if request.method == 'POST':
        is_visible = False
        if 'visible' in request.POST:
            is_visible = True

        is_queryable = False
        if 'queryable' in request.POST:
            is_queryable = True

        cached = False
        if 'cached' in request.POST:
            cached = True

        single_image = False
        if 'single_image' in request.POST:
            single_image = True
            cached = False

        allow_download = False
        if 'allow_download' in request.POST:
            allow_download = True

        allow_calculated_fields = False
        if 'allow_calculated_fields' in request.POST:
            allow_calculated_fields = True

        # Información detallada: HTML limpio si trae algo peligroso; ficha guiada si se envía
        (detailed_info_enabled, detailed_info_button_title, detailed_info_html,
         detailed_info_data) = detailed_info_utils.from_post(request.POST)

        assigned_read_roles = []
        assigned_write_roles = []
        assigned_manage_roles = []
        for key in request.POST:
            if 'read-usergroup-' in key:
                assigned_read_roles.append(key[len('read-usergroup-'):])
            elif 'write-usergroup-' in key:
                assigned_write_roles.append(key[len('write-usergroup-'):])
            elif 'manage-usergroup-' in key:
                assigned_manage_roles.append(key[len('manage-usergroup-'):])

        is_public = (request.POST.get('resource-is-public') is not None)

        try:
            maxFeatures = int(request.POST.get('max_features', 0))
        except:
            maxFeatures = 0

        time_enabled = False
        time_field=''
        time_endfield=''
        time_presentation = ''
        time_resolution_year = 0
        time_resolution_month = 0
        time_resolution_week = 0
        time_resolution_day = 0
        time_resolution_hour = 0
        time_resolution_minute = 0
        time_resolution_second = 0
        time_default_value_mode = ''
        time_default_value = ''

        time_resolution = ''

        if 'time_enabled' in request.POST:
            time_enabled = True
            time_field = request.POST.get('time_enabled_field')
            time_endfield = request.POST.get('time_enabled_endfield')
            time_presentation = request.POST.get('time_presentation')
            #time_resolution_year = request.POST.get('time_resolution_year')
            #time_resolution_month = request.POST.get('time_resolution_month')
            #time_resolution_week = request.POST.get('time_resolution_week')
            #time_resolution_day = request.POST.get('time_resolution_day')
            #time_resolution_hour = request.POST.get('time_resolution_hour')
            #time_resolution_minute = request.POST.get('time_resolution_minute')
            #time_resolution_second = request.POST.get('time_resolution_second')
            time_default_value_mode = request.POST.get('time_default_value_mode')
            time_default_value = request.POST.get('time_default_value')

            time_resolution = request.POST.get('time_resolution')


        form = CreateFeatureTypeForm(request.POST, request=request, layergroup_id=layergroup_id)
        if form.is_valid():
            try:
                msg = ''
                datastore = form.cleaned_data['datastore']
                server = geographic_servers.get_instance().get_server_by_id(datastore.workspace.server.id)
                layergroup = form.cleaned_data['layer_group']
                abstract = request.POST.get('md-abstract')
                
                if _valid_name_regex.search(form.cleaned_data['name']) == None:
                    msg = _("Invalid datastore name: '{value}'. Identifiers must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers").format(value=form.cleaned_data['name'])
                    form.add_error(None, msg)
                elif not utils.can_use_datastore(request, datastore):
                    msg = _("You are not allowed to use the selected datastore")
                    form.add_error(None, msg)
                elif not utils.can_use_layergroup(request, layergroup, permission=LayerGroupRole.PERM_INCLUDEINPROJECTS):
                    msg = _("You are not allowed to manage the selected layergroup")
                    form.add_error(None, msg)

                else:
                    if datastore.type == 'v_PostGIS' and time_enabled:
                        terr = utils.validate_temporal_layer_post_params(
                            time_enabled, time_field, time_presentation,
                            time_default_value_mode, time_default_value)
                        if terr:
                            form.add_error(None, terr)
                            raise utils.TemporalValidationFailed()
                    server.normalizeTableFields(form.cleaned_data['fields'])
                    server.createTable(form.cleaned_data)
                    extraParams = {}
                    if datastore.type == 'v_PostGIS':
                        extraParams['maxFeatures'] = maxFeatures

                    # first create the resource on the backend
                    do_add_layer(server, datastore, form.cleaned_data['name'], form.cleaned_data['title'], is_queryable, extraParams)

                    # Generar abstract estructurado si no existe (después de crear la tabla)
                    if not abstract:
                        abstract = _get_default_abstract(datastore.type, form.cleaned_data['title'])

                    # save it on DB if successfully created
                    newRecord = Layer(
                        datastore = datastore,
                        layer_group = form.cleaned_data['layer_group'],
                        name = form.cleaned_data['name'],
                        title = form.cleaned_data['title'],
                        abstract = abstract,
                        created_by = request.user.username,
                        type = form.cleaned_data['datastore'].type,
                        visible = is_visible,
                        queryable = is_queryable,
                        allow_download = allow_download,
                        allow_calculated_fields = allow_calculated_fields if datastore.type == 'v_PostGIS' else False,
                        cached = cached,
                        single_image = single_image
                    )
                    if not newRecord.source_name:
                        newRecord.source_name = newRecord.name
                    max_order = layergroup.layer_set.aggregate(Max('order')).get('order__max')
                    newRecord.order = max_order + 1 if max_order is not None else newRecord.order
                    newRecord.time_enabled = time_enabled
                    newRecord.time_enabled_field = time_field
                    newRecord.time_enabled_endfield = time_endfield
                    newRecord.time_presentation = time_presentation
                    newRecord.time_resolution_year = time_resolution_year
                    newRecord.time_resolution_month = time_resolution_month
                    newRecord.time_resolution_week = time_resolution_week
                    newRecord.time_resolution_day = time_resolution_day
                    newRecord.time_resolution_hour = time_resolution_hour
                    newRecord.time_resolution_minute = time_resolution_minute
                    newRecord.time_resolution_second = time_resolution_second
                    newRecord.time_default_value_mode = time_default_value_mode
                    newRecord.time_default_value = time_default_value
                    newRecord.time_resolution = time_resolution
                    newRecord.detailed_info_enabled = detailed_info_enabled
                    newRecord.detailed_info_button_title = detailed_info_button_title
                    newRecord.detailed_info_html = detailed_info_html
                    
                    # Guardar configuración inicial con campos especiales antes de layer_autoconfig
                    initial_conf = {
                        'fields': []
                    }
                    
                    for i in form.cleaned_data['fields']:
                        field_conf = {
                            'name': i['name'],
                            'gvsigol_type': i.get('gvsigol_type', ''),
                            'type_params': i.get('type_params', {})
                        }
                        initial_conf['fields'].append(field_conf)
                    
                    newRecord.conf = initial_conf
                    newRecord.save()
                    detailed_info_utils.save_data(newRecord, detailed_info_data)

                    for i in form.cleaned_data['fields']:
                        if 'enumkey' in i:
                            field_enum = LayerFieldEnumeration()
                            field_enum.layer = newRecord
                            field_enum.field = i['name']
                            field_enum.enumeration_id = int(i['enumkey'])
                            field_enum.multiple = True if i['type'] == 'multiple_enumeration' else False
                            field_enum.save()
                        if i.get('calculation'):
                            conflict = utils.get_field_calculation_conflict(
                                i.get('type'), i.get('calculation'), i.get('calculationLabel'))
                            if conflict:
                                raise ValueError(conflict)
                            try:
                                calculation = i.get('calculation')
                                procedure = TriggerProcedure.objects.get(signature=calculation)
                                trigger = Trigger()
                                trigger.layer = newRecord
                                trigger.field = i['name']
                                trigger.procedure = procedure
                                trigger.save()

                                trigger.install()
                            except Exception:
                                logger.exception("Error creating trigger for calculated field")
                                raise

                    featuretype = {
                        'max_features': maxFeatures
                    }
                    utils.set_layer_permissions(newRecord, is_public, assigned_read_roles, assigned_write_roles, assigned_manage_roles)
                    if newRecord.cached:
                        tasks.update_wmts_layer_info.apply_async(args=[newRecord.id])
                    do_config_layer(server, newRecord, featuretype)

                    if redirect_to_layergroup:
                        new_layergroup_id = newRecord.layer_group.id
                        if project_id:
                            to_url = reverse('layergroup_update_with_project', kwargs={'lgid': new_layergroup_id, 'project_id': project_id}) + query_string
                        else:
                            to_url = reverse('layergroup_update', kwargs={'lgid': new_layergroup_id}) + query_string
                    else:
                        to_url = back_url
                    return HttpResponseRedirect(to_url)

            except utils.TemporalValidationFailed:
                pass
            except psycopg2.errors.DuplicateTable as e1:
                logger.exception("Error creating layer: table already exists")
                try:
                    msg = e1.get_message()
                except Exception:
                    msg = _("Error: table already exists. Try to publish the layer instead of creating an empty one.")
                form.add_error(None, msg)
            except Exception as e:
                logger.exception("Error creating layer")
                try:
                    msg = e.get_message()
                except Exception:
                    msg = str(e) or _("Error: layer could not be published")
                # FIXME: the backend should raise more specific exceptions to identify the cause (e.g. layer exists, backend is offline)
                form.add_error(None, msg)

            roles = utils.get_layer_checked_roles_from_user_input(assigned_read_roles, assigned_write_roles, assigned_manage_roles)
            data = {
                'form': form,
                'message': msg,
                'layer_type': layer_type,
                'enumerations': get_currentuser_enumerations(request),
                'roles': roles,
                'resource_is_public': is_public,
                'project_id': project_id,
                'from_redirect': from_redirect,
                'detailed_info_enabled': detailed_info_enabled,
                'detailed_info_button_title': detailed_info_button_title,
                'detailed_info_html': detailed_info_html,
                'back_url': back_url
            }
            data['detailed_info_form'] = detailed_info_utils.form_context(None, request.POST.get('detailed_info'))
            return render(request, "layer_create.html", data)

        else:
            forms = []
            if 'gvsigol_plugin_form' in INSTALLED_APPS:
                from gvsigol_plugin_form.models import Form
                forms = Form.objects.all()
            roles = utils.get_layer_checked_roles_from_user_input(assigned_read_roles, assigned_write_roles, assigned_manage_roles)
            # gol_area_m2 ahora se gestiona desde ConnectionTrigger calc_area_native
            available_procedures = TriggerProcedure.objects.exclude(signature='public.gol_area_m2(text)')
            data = {
                'form': form,
                'forms': forms,
                'layer_type': layer_type,
                'enumerations': get_currentuser_enumerations(request),
                'procedures': available_procedures,
                'roles': roles,
                'resource_is_public': is_public,
                'redirect_to_layergroup': redirect_to_layergroup,
                'layergroup_id': layergroup_id,
                'project_id': project_id,
                'from_redirect': from_redirect,
                'detailed_info_enabled': detailed_info_enabled,
                'detailed_info_button_title': detailed_info_button_title,
                'detailed_info_html': detailed_info_html,
                'back_url': back_url
            }
            data['detailed_info_form'] = detailed_info_utils.form_context(None, request.POST.get('detailed_info'))
            return render(request, "layer_create.html", data)

    else:
        form = CreateFeatureTypeForm(request=request, layergroup_id=layergroup_id)
        forms = []

        if 'gvsigol_plugin_form' in INSTALLED_APPS:
            from gvsigol_plugin_form.models import Form
            forms = Form.objects.all()
        # since created layers are empty, it makes sense to set write permissions for the creator
        roles = utils.get_all_user_roles_checked_by_layer(None, get_primary_user_role(request), creator_all=True)
        # gol_area_m2 ahora se gestiona desde ConnectionTrigger calc_area_native
        available_procedures = TriggerProcedure.objects.exclude(signature='public.gol_area_m2(text)')
        data = {
            'form': form,
            'forms': forms,
            'layer_type': layer_type,
            'enumerations': get_currentuser_enumerations(request),
            'procedures': available_procedures,
            'roles': roles,
            'resource_is_public': False,
            'redirect_to_layergroup': redirect_to_layergroup,
            'layergroup_id': layergroup_id,
            'project_id': project_id,
            'from_redirect': from_redirect,
            'back_url': back_url
        }
        data['detailed_info_form'] = detailed_info_utils.form_context(None, request.POST.get('detailed_info') if request.method == 'POST' else None)
        return render(request, "layer_create.html", data)

    return HttpResponseBadRequest()


def get_currentuser_enumerations(request):
    enumeration_list = None
    if request.user.is_superuser:
        enumeration_list = Enumeration.objects.all()
    else:
        enumeration_list = Enumeration.objects.filter(created_by__exact=request.user.username)
        users = User.objects.all()
        for user in users:
            if user.is_superuser:
                enumeration_list2 = Enumeration.objects.filter(created_by__exact=user.username)
                enumeration_list = enumeration_list | enumeration_list2
    return enumeration_list

@login_required()
@staff_required
def enumeration_list(request):

    enumeration_list = None
    if request.user.is_superuser:
        enumeration_list = Enumeration.objects.all()
    else:
        enumeration_list = Enumeration.objects.filter(created_by__exact=request.user.username)

    enumerations = []
    for e in enumeration_list:
        enum = {}
        enum['id'] = e.id
        enum['name'] = e.name
        enum['title'] = e.title
        enumerations.append(enum)

    response = {
        'enumerations': enumerations
    }
    return render(request, 'enumeration_list.html', response)


def _enumeration_name_taken(name):
    """El nombre ya está en uso, sin distinguir mayúsculas ni espacios a los lados."""
    wanted = name.strip().lower()
    return any((n or '').strip().lower() == wanted
               for n in Enumeration.objects.values_list('name', flat=True))


def _suggest_enumeration_name():
    """Primer enm_<n> libre. Antes se usaba el número de enumeraciones, que tras
    borrar alguna podía proponer un nombre ya existente."""
    taken = set((n or '').strip().lower() for n in Enumeration.objects.values_list('name', flat=True))
    index = len(taken)
    while 'enm_' + str(index) in taken:
        index += 1
    return 'enm_' + str(index)


def _enumeration_items_from_post(post):
    """Elementos del formulario en el orden en que llegan, sin vacíos ni dobles espacios."""
    items_data = []
    for key in post:
        if 'item-content' in key:
            aux_name = post.get(key).strip()
            while '  ' in aux_name:
                aux_name = aux_name.replace('  ', ' ')
            if aux_name.__len__() > 0:
                items_data.append(aux_name)
    return items_data


@login_required()
@staff_required
def enumeration_add(request):
    if request.method == 'POST':
        name = (request.POST.get('enumeration_name') or '').strip()
        title = (request.POST.get('enumeration_title') or '').strip()
        order_type = request.POST.get('order_type')
        if order_type not in (Enumeration.MANUAL, Enumeration.ALPHABETICAL):
            order_type = Enumeration.MANUAL
        show_first_value = False
        if 'show_first_value' in request.POST:
            show_first_value = True
        items_data = _enumeration_items_from_post(request.POST)

        message = None
        if not name:
            message = _('You must enter a name for the enumeration')
        elif _enumeration_name_taken(name):
            message = _('Name already taken')
        elif title == '':
            message = _('You must enter a title for enumeration')

        if message:
            # Se vuelve a mostrar lo que había escrito para no perderlo
            return render(request, 'enumeration_add.html', {
                'message': message,
                'enum_name': name,
                'enum_title': title,
                'order_type': order_type,
                'show_first_value': show_first_value,
                'items': [{'id': 'r' + str(i), 'name': n} for i, n in enumerate(items_data)],
                'MANUAL': Enumeration.MANUAL,
                'ALPHABETICAL': Enumeration.ALPHABETICAL
            })

        enum = Enumeration(
            name = name,
            title = title,
            created_by = request.user.username,
            order_type = order_type,
            show_first_value = show_first_value
        )
        enum.save()

        if order_type == Enumeration.ALPHABETICAL:
            items_data.sort(key=lambda x: x.lower())

        for index, item_name in enumerate(items_data):
            item = EnumerationItem(
                enumeration = enum,
                name = item_name,
                selected = False,
                order = index
            )
            item.save()

        return redirect('enumeration_list')

    else:
        return render(request, 'enumeration_add.html', {
            'enum_name': _suggest_enumeration_name(),
            'MANUAL': Enumeration.MANUAL,
            'ALPHABETICAL': Enumeration.ALPHABETICAL
        })


def _can_manage_enumeration(user, eid):
    """Modifica o borra una enumeración quien la creó o un superusuario (la lista ya filtra así)."""
    if user.is_superuser:
        return True
    try:
        return Enumeration.objects.filter(id=int(eid), created_by__exact=user.username).exists()
    except (TypeError, ValueError):
        return False


@login_required()
@staff_required
def enumeration_update(request, eid):
    if not _can_manage_enumeration(request.user, eid):
        return forbidden_view(request)
    if request.method == 'POST':
        name = request.POST.get('enumeration_name')
        title = request.POST.get('enumeration_title')
        order_type = request.POST.get('order_type')
        toc_value = request.POST.get('toc_value', '{}')
        show_first_value = False
        if 'show_first_value' in request.POST:
            show_first_value = True

        if not name or not title:
            enum = Enumeration.objects.get(id=int(eid))
            if enum.order_type == Enumeration.ALPHABETICAL:
                items = EnumerationItem.objects.filter(enumeration_id=enum.id).order_by('name')
            else:
                items = EnumerationItem.objects.filter(enumeration_id=enum.id).order_by('order')
            return render(request, 'enumeration_update.html', {
                'eid': eid,
                'enumeration': enum,
                'items': items,
                'count': len(items) + 1,
                'MANUAL': Enumeration.MANUAL,
                'ALPHABETICAL': Enumeration.ALPHABETICAL,
                'message': _('Name and title are required')
            })

        try:
            with transaction.atomic():
                enum = Enumeration.objects.get(id=int(eid))

                enum.name = name
                enum.title = title
                enum.order_type = order_type
                enum.show_first_value = show_first_value
                enum.save()

                items = EnumerationItem.objects.filter(enumeration_id=enum.id)
                for i in items:
                    i.delete()

                if order_type == Enumeration.ALPHABETICAL:
                    items_data = []
                    for key in request.POST:
                        if 'item-content' in key:
                            aux_name = request.POST.get(key).strip()
                            while '  ' in aux_name:
                                aux_name = aux_name.replace('  ', ' ')
                            if aux_name.__len__() > 0:
                                items_data.append(aux_name)
                    
                    items_data.sort(key=lambda x: x.lower())
                    
                    for index, item_name in enumerate(items_data):
                        item = EnumerationItem(
                            enumeration = enum,
                            name = item_name,
                            selected = False,
                            order = index 
                        )
                        item.save()
                else:
                    # Orden manual: usar el orden del drag & drop
                    try:
                        toc_data = json.loads(toc_value)
                        
                        sorted_items = sorted(toc_data.items(), key=lambda x: x[1].get('order', 0))
                        
                        for item_id, item_data in sorted_items:
                            item_name = item_data.get('name', '')
                            if item_name:
                                item = EnumerationItem(
                                    enumeration = enum,
                                    name = item_name,
                                    selected = False,
                                    order = item_data.get('order', 0)
                                )
                                item.save()
                                print(f"Saved item: {item_name} with order: {item_data.get('order', 0)}")
                    except (json.JSONDecodeError, KeyError) as e:
                        print(f"Error parsing toc_value: {e}")
                        # Fallback: recopilar items del formulario
                        items_data = []
                        for key in request.POST:
                            if 'item-content' in key:
                                aux_name = request.POST.get(key).strip()
                                while '  ' in aux_name:
                                    aux_name = aux_name.replace('  ', ' ')
                                if aux_name.__len__() > 0:
                                    items_data.append(aux_name)
                        
                        for index, item_name in enumerate(items_data):
                            item = EnumerationItem(
                                enumeration = enum,
                                name = item_name,
                                selected = False,
                                order = index 
                            )
                            item.save()

        except Exception as e:
            print(f"Error in enumeration_update: {e}")
            enum = Enumeration.objects.get(id=int(eid))
            if enum.order_type == Enumeration.ALPHABETICAL:
                items = EnumerationItem.objects.filter(enumeration_id=enum.id).order_by('name')
            else:
                items = EnumerationItem.objects.filter(enumeration_id=enum.id).order_by('order')
            return render(request, 'enumeration_update.html', {
                'eid': eid,
                'enumeration': enum,
                'items': items,
                'count': len(items) + 1,
                'MANUAL': Enumeration.MANUAL,
                'ALPHABETICAL': Enumeration.ALPHABETICAL,
                'message': _('Error updating enumeration: ') + str(e)
            })

        return redirect('enumeration_list')

    else:
        enum = Enumeration.objects.get(id=int(eid))
        if enum.order_type == Enumeration.ALPHABETICAL:
            items = EnumerationItem.objects.filter(enumeration_id=enum.id).order_by('name')
        else:
            items = EnumerationItem.objects.filter(enumeration_id=enum.id).order_by('order')

        return render(request, 'enumeration_update.html', {
            'eid': eid,
            'enumeration': enum,
            'items': items,
            'count': len(items) + 1,
            'MANUAL': Enumeration.MANUAL,
            'ALPHABETICAL': Enumeration.ALPHABETICAL
        })


@csrf_exempt
@public_api_throttle()
def get_enumeration(request):
    if request.method == 'POST':
        enumerations = []
        enum_names = request.POST.get('enum_names')
        layer_name = request.POST.get('layer_name')
        workspace = request.POST.get('workspace')
        if enum_names.__len__() > 0:
            layer = Layer.objects.get(name=layer_name, datastore__workspace__name=workspace)
            enum_names_array = enum_names.split(',')
            for enum_name in enum_names_array:
                enum = utils.get_enum_entry(layer, enum_name)
                enum_items = utils.get_enum_item_list(layer, enum_name, enum=enum)
                title = enum.title if enum is not None else 'No title defined'
                items = []
                for i in enum_items:
                    item = {}
                    item['name'] = i.name
                    item['selected'] = i.selected
                    items.append(item)

                enumeration = {
                    'title': title,
                    'items': items,
                    'name': enum_name
                }

                enumerations.append(enumeration)

        response = {
            'enumerations': enumerations
        }

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')


@login_required()
@staff_required
def enumeration_delete(request, eid):
    if not _can_manage_enumeration(request.user, eid):
        return HttpResponseForbidden()
    if request.method == 'POST':
        enum = Enumeration.objects.get(id=int(eid))
        enum.delete()
        response = {
            'deleted': True
        }
        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')


@require_GET
@login_required()
@superuser_required
def get_geom_tables(request, datastore_id):
    if request.method == 'GET':
        try:
            ds = Datastore.objects.get(pk=datastore_id)
            gs = geographic_servers.get_instance().get_server_by_id(ds.workspace.server.id)
            tables = gs.getGeomColumns(ds)
            data = { 'tables': tables}
            return render(request, 'geom_table_list.html', data)
        except:
            pass
    return HttpResponseBadRequest()

def is_grouped_symbology_request(request, url, aux_response, styles, future_session):
    result = aux_response.result()
    if result.status_code == 200:
        try:
            geojson = json.loads(result.text)

            for i in range(0, len(geojson['features'])):
                properties = geojson['features'][i].get('properties')
                if 'count' in properties and properties.get('count') == 1:
                    style_default = None
                    for style in styles:
                        if style['name'].endswith('_default'):
                            style_default = style['name']

                    #if style_default:
                        #url = url.replace('STYLES=', 'STYLES='+style_default)
                    if 'username' in request.session and 'password' in request.session:
                        if request.session['username'] is not None and request.session['password'] is not None:
                            auth2 = (request.session['username'], request.session['password'])
                            aux_response = future_session.get(url, auth=auth2, verify=False, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
        except:
            return aux_response
    return aux_response

@csrf_exempt
@public_api_throttle('public_heavy', 'PUBLIC_API_HEAVY_RATE')
def get_feature_info(request):
    if request.method == 'POST':
        results = []
        layers_str = request.POST.get('layers_json')
        layers_json = json.loads(layers_str)

        layers_array = layers_json
        full_features = []

        rs = []
        response = {
        }
        urls = []

        try:
            fut_session = FuturesSession()
            for layer in layers_array:
                layer['url'] = core_utils.get_absolute_url(layer['url'], request.META)
                url = layer['url']
                if layer['external']:
                    styles = []
                    if 'styles' in layer:
                        styles = layer['styles']
                    aux_response = fut_session.get(url, verify=False, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), proxies=settings.PROXIES)
                    rs.append(is_grouped_symbology_request(request, url, aux_response, styles, fut_session))

                else:
                    styles = []
                    urls.append(url)
                    query_layer = layer['query_layer']
                    ws = None
                    if 'workspace' in layer:
                        ws = layer['workspace']

                    cluster = False
                    for s in styles:
                        if s['is_default'] == True:
                            style_name = s['name']
                            if Style.objects.filter(type = 'CP', name=style_name, stylelayer__layer__name=query_layer, stylelayer__layer__datastore__workspace__name=ws).exists():
                                cluster = True

                    print(url)
                    auth2 = None
                    headers = None
                    if query_layer != 'plg_catastro' and \
                            ((request.session.get('username') is not None and \
                            request.session.get('password') is not None) or \
                            request.session.get('oidc_access_token')):
                        servers = Server.objects.all()
                        url_obj = urlparse(url)
                        for server in servers:
                            server_url_obj = urlparse(server.frontend_url)
                            if url_obj.netloc == server_url_obj.netloc:
                                auth2, headers = utils.getAuthElements(request)
                            elif server_url_obj.netloc == '':
                                for host in settings.ALLOWED_HOST_NAMES:
                                    host_obj = urlparse(host)
                                    if url_obj.netloc == host_obj.netloc:
                                        auth2, headers = utils.getAuthElements(request)
                                if auth2 or headers:
                                    break

                    aux_response = fut_session.get(url, auth=auth2, headers=headers, verify=False, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), proxies=settings.PROXIES)
                    rs.append(is_grouped_symbology_request(request, url, aux_response, styles, fut_session))

            i=0
            for layer in layers_array:
                url = layer['url']
                query_layer = layer['query_layer']
                ws= None
                if 'workspace' in layer:
                    ws = layer['workspace']

                res = rs[i].result()
                if res.status_code == 200:
                    results.append({
                        'url': url,
                        'query_layer': query_layer,
                        'ws': ws,
                        'response': res.text
                        })
                i = i + 1
        except Exception as e:
            print(str(e))
            response = {
                'error':  str(str(e)),
                'urls': urls
            }

        for resultset in results:

            url = resultset['url']
            query_layer = resultset['query_layer']
            ws = resultset['ws']

            features = None
            if query_layer == 'plg_catastro':
                html_content = html.document_fromstring(resultset['response'].encode('ascii'))
                for el in html_content.xpath('//body//a'):
                    feat = {}
                    feat['type'] = 'catastro'
                    feat['text'] = el.text
                    feat['href'] = el.xpath('@href')[0]
                    feat['query_layer'] = query_layer
                    features = []
                    features.append(feat)

            else:
                if resultset.get('response'):
                    try:
                        geojson = json.loads(resultset.get('response'))
                        if ws:
                            w = Workspace.objects.get(name__exact=ws)
                            layer = Layer.objects.get(name=query_layer, datastore__workspace__name=w.name)

                            for i in range(0, len(geojson['features'])):
                                fid = geojson['features'][i].get('id')
                                resources = []
                                if fid.__len__() > 0:
                                    if not cluster:
                                        fid = geojson['features'][i].get('id').split('.')[1]
                                        try:
                                            layer_resources = LayerResource.objects.filter(layer_id=layer.id).filter(feature=fid)
                                            for lr in layer_resources:
                                                res_type = utils.get_resource_type_label(lr.type)
                                                resource = {
                                                    'type': res_type,
                                                    'url': lr.get_url(),
                                                    'title': lr.title,
                                                    'name': lr.path.split('/')[-1],
                                                    'id': lr.id
                                                }
                                                resources.append(resource)
                                        except Exception as e:
                                            print(str(e))
                                    else:
                                        geojson['features'][i]['resources'] = resources
                                        geojson['features'][i]['all_correct'] = resultset['response']
                                        geojson['features'][i]['feature'] = fid
                                        geojson['features'][i]['layer_name'] = resultset['query_layer']

                                        features = get_clustered_values(geojson['features'], layer.datastore.name)

                                else:
                                    geojson['features'][i]['type']= 'raster'

                                if not cluster:
                                    geojson['features'][i]['resources'] = resources
                                    geojson['features'][i]['all_correct'] = resultset['response']
                                    geojson['features'][i]['feature'] = fid
                                    geojson['features'][i]['layer_name'] = resultset['query_layer']
                            if not cluster:
                                features = geojson['features']
                        else:
                            for i in range(0, len(geojson['features'])):
                                fid = geojson['features'][i].get('id')
                                geojson['features'][i]['resources'] = []
                                geojson['features'][i]['all_correct'] = resultset['response']
                                geojson['features'][i]['feature'] = fid
                                geojson['features'][i]['layer_name'] = resultset['query_layer']

                            features = geojson['features']

                    except Exception as e:
                        print(str(e))
                        feat = {}
                        feat['type'] = 'plain_or_html'
                        feat['text'] = resultset.get('response')
                        feat['query_layer'] = query_layer
                        features = []
                        features.append(feat)

            if features:
                full_features = full_features + features

            response = {
                'features': full_features
            }

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')

def get_clustered_values(geojson, ds_name):

    datastore = Datastore.objects.get(name__exact=ds_name)
    params = json.loads(datastore.connection_params)
    host = params['host']
    port = params['port']
    dbname = params['database']
    user = params['user']
    passwd = params['passwd']

    conn = psycopg2.connect(database=dbname, host=host, port=port, user=user, password=passwd)
    cur = conn.cursor()

    lyr_name = geojson[0]['layer_name']
    limit = geojson[0]['properties']['count']

    coordinates = geojson[0]['geometry']['coordinates']

    features = []

    query = sql.SQL("SELECT row_to_json(fila) FROM (SELECT * FROM {schema}.{lyr} ORDER BY ST_DISTANCE('SRID=3857;POINT({x_} {y_})'::geometry, ST_TRANSFORM(wkb_geometry, 3857)) ASC LIMIT %s) AS fila").format(
        schema = sql.Identifier(ds_name),
        lyr = sql.Identifier(lyr_name),
        x_ = sql.SQL(str(coordinates[0])),
        y_ = sql.SQL(str(coordinates[1]))
    )
    cur.execute(query,[limit])

    """
    geombbox = json.dumps(geojson[0]['properties']['geomBBOX'])
    query = sql.SQL("SELECT row_to_json(fila) FROM (SELECT * FROM {schema}.{lyr} WHERE ST_INTERSECTS(ST_SetSRID(ST_GeomFromGeoJSON(%s), 3857), ST_TRANSFORM(wkb_geometry, 3857)) = true ) AS fila").format(
            schema = sql.Identifier(ds_name),
            lyr = sql.Identifier(lyr_name)
        )

    cur.execute(query,[str(geombbox)])
    """

    for row in cur:
        f = {}
        f['type'] = 'Feature'
        f['id'] =lyr_name+'.'+str(row[0]['ogc_fid'])
        f['geometry'] = row[0]['wkb_geometry']
        f['properties'] = row[0]
        del f['properties']['wkb_geometry']
        f['resources'] = []
        f['feature'] = str(row[0]['ogc_fid'])
        f['layer_name'] = lyr_name

        features.append(f)

    return features

@csrf_exempt
@public_api_throttle()
def get_unique_values(request):
    if request.method == 'POST':
        layer_name = request.POST.get('layer_name')
        layer_ws = request.POST.get('layer_ws')
        field = request.POST.get('field')

        workspace = Workspace.objects.get(name__exact=layer_ws)
        layer = Layer.objects.get(name=layer_name, datastore__workspace__name=workspace.name)
        if not utils.can_read_layer(request, layer):
            return HttpResponseForbidden(json.dumps({'values': []}), content_type='application/json')

        # limit es opcional (lo mandan las expresiones de simbología): sin él, como siempre
        try:
            limit = int(request.POST.get('limit') or 0)
        except (TypeError, ValueError):
            limit = 0
        limit = min(limit, 5000) if limit > 0 else None

        i, source_name, schema = layer.get_db_connection()
        with i as c:
            if limit:
                unique_fields = c.get_unique_values(schema, source_name, field, limit=limit + 1)
                result = {'values': unique_fields[:limit], 'truncated': len(unique_fields) > limit, 'limit': limit}
            else:
                result = {'values': c.get_unique_values(schema, source_name, field)}
            return HttpResponse(json.dumps(result, indent=4), content_type='application/json')


def is_numeric_type(type):
    if type == 'smallint' or type == 'integer' or type == 'bigint' or type == 'decimal' or type == 'numeric' or type == 'real' or type == 'double precision' or type == 'smallserial' or type == 'serial' or type == 'bigserial':
        return True;
    return False;


def is_string_type(type):
    if type.startswith('character varying') or type.startswith('varchar') or type.startswith('character') or type.startswith('char') or type.startswith('text') or type == 'enumeration':
        return True;
    return False;

@csrf_exempt
@public_api_throttle()
def get_datatable_data(request):
    if request.method == 'POST':
        layer_name = request.POST.get('layer_name')
        workspace = request.POST.get('workspace')
        layer = Layer.objects.select_related("datastore__workspace__server") \
                    .get(name=layer_name, datastore__workspace__name=workspace)
        if not utils.can_read_layer(request, layer):
            response = {
                'draw': 0,
                'recordsTotal': 0,
                'recordsFiltered': 0,
                'data': []
            }
            return HttpResponseForbidden(json.dumps(response), content_type='application/json')
        qualified_name = workspace + ":" + layer_name
        wfs_url = request.POST.get('wfs_url')
        property_name = request.POST.get('property_name')
        properties_with_type = request.POST.get('properties_with_type')
        start_index = request.POST.get('start')
        max_features = request.POST.get('length')
        draw = request.POST.get('draw')
        search_value = request.POST.get('search[value]')
        cql_filter = request.POST.get('cql_filter')

        values = None
        recordsTotal = 0
        recordsFiltered = 0

        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        definition = gs.getFeaturetype(layer.datastore.workspace, layer.datastore, layer.name, layer.title)
        aux_property_name = ' '
        sortby_field = None
        if 'featureType' in definition and 'attributes' in definition['featureType'] and 'attribute' in definition['featureType']['attributes']:
            attributes = definition['featureType']['attributes']['attribute']
            if isinstance(attributes, list):
                for attribute in attributes:
                    aux_property_name += str(attribute['name']) + ' '
                    if not sortby_field and not 'jts.geom' in attribute['binding']:
                        sortby_field = attribute['name']
            else:
                attribute = attributes
                aux_property_name += str(attribute['name']) + ' '
                if not sortby_field and not 'jts.geom' in attribute['binding']:
                    sortby_field = attribute['name']

        num_fields = property_name.split(',').__len__()
        found = -1
        idx = 0
        while found == -1 and num_fields - 1 >= idx:
            if not sortby_field:
                sortby_field = property_name.split(',')[idx]
            found = aux_property_name.find(' ' + sortby_field + ' ')
            idx = idx + 1
        property_name = aux_property_name.strip().replace(' ',',')

        params = json.loads(layer.datastore.connection_params)
        if not sortby_field:
            sortby_field = property_name.split(',')[0]

        if sortby_field == 'wkb_geometry' and num_fields > 1:
            sortby_field = property_name.split(',')[1]

        '''
        i = Introspect(database=params['database'], host=params['host'], port=params['port'], user=params['user'], password=params['passwd'])
        pk_defs = i.get_pk_columns(layer.name, params.get('schema', 'public'))
        i.close()

        if len(pk_defs) >= 1:
            sortby_field = str(pk_defs[0])
        '''

        #wfs_url = request.META['HTTP_ORIGIN'] + wfs_url
        wfs_url = core_utils.get_absolute_url(wfs_url, request.META)
        try:
            if search_value == '':
                values = {
                    'SERVICE': 'WFS',
                    'VERSION': '1.1.0',
                    'REQUEST': 'GetFeature',
                    'TYPENAME': qualified_name,
                    'OUTPUTFORMAT': 'application/json',
                    'MAXFEATURES': max_features,
                    'STARTINDEX': start_index,
                    'PROPERTYNAME': property_name
                }

                if sortby_field != 'wkb_geometry':
                    values['SORTBY'] = sortby_field

                if cql_filter != '':
                    values['cql_filter'] = cql_filter

                recordsTotal = gs.getFeatureCount(request, wfs_url, qualified_name, None)
                recordsFiltered = gs.getFeatureCount(request, wfs_url, qualified_name, cql_filter)
                #recordsFiltered = recordsTotal

            else:
                properties = properties_with_type.split(',')
                geoserver_fields = property_name.split(',')
                raw_search_cql = '('
                for p in properties:
                    if p.split('|')[0] != 'id' and p.split('|')[0] in geoserver_fields:
                        if is_string_type(p.split('|')[1]):
                            raw_search_cql += p.split('|')[0] + " ILIKE '%" + search_value.replace('?', '_') +"%'"
                            raw_search_cql += ' OR '

                        elif is_numeric_type(p.split('|')[1]):
                            if search_value.isdigit():
                                raw_search_cql += p.split('|')[0] + ' = ' + search_value
                                raw_search_cql += ' OR '

                if raw_search_cql.endswith(' OR '):
                    raw_search_cql = raw_search_cql[:-4]

                raw_search_cql += ')'
                if raw_search_cql == '()':
                    raw_search_cql = ''

                values = {
                    'SERVICE': 'WFS',
                    'VERSION': '1.1.0',
                    'REQUEST': 'GetFeature',
                    'TYPENAME': qualified_name,
                    'OUTPUTFORMAT': 'application/json',
                    'MAXFEATURES': max_features,
                    'STARTINDEX': start_index,
                    'PROPERTYNAME': property_name
                }
                if sortby_field != 'wkb_geometry':
                    values['SORTBY'] = sortby_field

                if cql_filter == '':
                    values['cql_filter'] = raw_search_cql
                else:
                    values['cql_filter'] = cql_filter + ' AND ' + raw_search_cql
                recordsTotal = gs.getFeatureCount(request, wfs_url, qualified_name, None)
                recordsFiltered = gs.getFeatureCount(request, wfs_url, qualified_name, values['cql_filter'])

            req = gs.getUserAuthSession(request)
            response = req.post(wfs_url, data=values, verify=False, proxies=settings.PROXIES)
            try:
                geojson = response.json()
            except:
                logger.error("wfs request error. Status_code: {}".format(response.status_code))
                logger.error(response.text)
                raise

            data = []
            for f in geojson['features']:
                row = {}
                for p in f['properties']:
                    row[p] = f['properties'][p]
                row['featureid'] = f['id']
                data.append(row)

            response = {
                'draw': int(draw),
                'recordsTotal': recordsTotal,
                'recordsFiltered': recordsFiltered,
                'data': data
            }

        except Exception as e:
            logger.exception("Error building get_datatable_data")
            response = {
                'draw': 0,
                'recordsTotal': 0,
                'recordsFiltered': 0,
                'data': []
            }
            pass

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')


@csrf_exempt
@public_api_throttle()
def get_feature_wfs(request):
    if request.method == 'POST':
        layer_name = request.POST.get('layer_name')
        workspace = request.POST.get('workspace')
        layer = Layer.objects.select_related("datastore__workspace__server") \
                    .get(name=layer_name, datastore__workspace__name=workspace)
        if not utils.can_read_layer(request, layer):
            return HttpResponseForbidden('{"data": []}', content_type='application/json')
        field = request.POST.get('field')
        field_type = request.POST.get('field_type')
        value = request.POST.get('value')
        operator = request.POST.get('operator')

        try:
            wfs_url = layer.datastore.workspace.server.getWfsEndpoint(workspace)
            wfs_url = core_utils.get_absolute_url(wfs_url, request.META)

            cql_filter = None
            if operator == 'equal_to':
                if field_type == 'character varying' or field_type == 'enumeration':
                    cql_filter = field + "='" + value + "'"
                else:
                    cql_filter = field + "=" + value

            elif operator == 'smaller_than':
                cql_filter = field + "<" + value

            elif operator == 'greater_than':
                cql_filter = field + ">" + value

            data = {
                "SERVICE": "WFS",
                "VERSION": "1.1.0",
                "REQUEST": "GetFeature",
                "TYPENAME": layer_name,
                "OUTPUTFORMAT": "application/json",
                "MAXFEATURES": 500,
                "CQL_FILTER": cql_filter.encode('utf-8')
            }

            params = urllib.parse.urlencode(data)
            if not layer.external:
                session = utils.getUserAuthSession(request)
            else:
                session = requests.Session()
            print(wfs_url + "?" + params)
            response = session.post(wfs_url, data=data, verify=False, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), proxies=settings.PROXIES)
            geojson = response.json()

            data = []
            for f in geojson['features']:
                row = {}
                for p in f['properties']:
                    row[p] = f['properties'][p]
                row['featureid'] = f['id']
                data.append(row)

            response = {
                'data': data
            }

        except Exception as e:
            logger.exception("Error getting WFS feature")
            response = {
                'data': []
            }
            pass

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')


@csrf_exempt
@public_api_throttle()
def get_feature_resources(request):
    if request.method == 'POST':
        query_layer = request.POST.get('query_layer')
        workspace = request.POST.get('workspace')
        fid = request.POST.get('fid')
        try:
            layer = Layer.objects.get(name=query_layer, datastore__workspace__name=workspace)
            if not utils.can_read_feature(request, layer, fid):
                return HttpResponseForbidden()
            layer_resources = LayerResource.objects.filter(layer_id=layer.id).filter(feature=int(fid))
            resources = []
            for lr in layer_resources:
                url = lr.get_url()
                name = lr.path.split('/')[-1]
                title = lr.title
                res_type = utils.get_resource_type_label(lr.type)
                resource = {
                    'type': res_type,
                    'url': url,
                    'name': name,
                    'title': title,
                    'rid': lr.id
                }
                resources.append(resource)
        except Exception as e:
            print(str(e))

        response = {
            'resources': resources
        }

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')

@require_safe
@public_api_throttle()
def get_resource(request, resource_id):
    try:
        resource = LayerResource.objects.get(id=resource_id)
        if not utils.can_read_feature(request, resource.layer, resource.feature):
            return HttpResponseForbidden()
        return sendfile(request, resource.get_abspath(), attachment=False)
    except:
        logger.exception("Error getting resource")
        return HttpResponseNotFound()

@login_required()
def upload_resources(request):
    if request.method == 'POST':
        ws_name = request.POST.get('workspace')
        layer_name = request.POST.get('layer_name')
        fid = request.POST.get('fid')
        version = request.POST.get('version', 0)
        if ":" in layer_name:
            layer_name = layer_name.split(":")[1]
        layer = Layer.objects.get(name=layer_name, datastore__workspace__name=ws_name)
        if not utils.can_write_feature(request, layer, fid):
            return HttpResponseForbidden()
        if 'resource' in request.FILES:
            """
            Don't check version for resource upload. The uploads will run concurrently if
            several files are uploaded, so we could get inconsistent versions.
            Since modification of resources is not allowed now (only add/remove is allowed),
            increasing the version number should be enough for uploads.
            """
            resource = request.FILES['resource']
            res_type = utils.get_resource_type(resource.content_type)
            (saved, path) = resource_manager.save_resource(resource, layer.id, res_type)
            if saved:
                res = LayerResource()
                res.feature = int(fid)
                res.layer = layer
                res.path = path
                res.title = resource.name
                res.type = res_type
                res.created = timezone.now()
                res.save()
                response = {'success': True, 'id': res.pk, 'path': path}
                version, version_date = utils.update_feat_version(res.layer, res.feature)
                if version is not None:
                    signals.layerresource_created.send(sender=res.__class__,
                       layer=res.layer,
                       featid=res.feature,
                       resource_id=res.pk,
                       version=version,
                       path=path,
                       user=request.user)
                    response['feat_version'] = version
                    response['feat_date'] = str(version_date)
            else:
                response = {'success': False}
        else:
            response = {'success': False}
    return HttpResponse(json.dumps(response, indent=4), content_type='application/json')


@login_required()
def delete_resource(request):
    if request.method == 'POST':
        rid = request.POST.get('rid')
        version = request.POST.get(settings.VERSION_FIELD, 0)
        try:
            resource = LayerResource.objects.get(id=int(rid))
            if not utils.can_write_feature(request, resource.layer, resource.feature):
                return HttpResponseForbidden()
            check_version = utils.check_feature_version(resource.layer, resource.feature, int(version))
            if check_version == False:
                response = HttpResponse("Version conflict")
                response.status_code = 409
                return response
            featid = resource.feature
            lyrid = resource.layer.id
            resource.delete()
            historical_filepath = resource_manager.delete_resource(resource)
            response = {'deleted': True, 'featid': featid, 'lyrid': lyrid, 'path': historical_filepath}
            if check_version is not None:
                version, version_date = utils.update_feat_version(resource.layer, resource.feature)
                signals.layerresource_deleted.send(sender=None,
                                                   layer=resource.layer,
                                                   featid=featid,
                                                   resource_id=resource.pk,
                                                   version=version,
                                                   historical_path=historical_filepath,
                                                   user=request.user)
                response['feat_version'] = version
                response['feat_date'] = str(version_date)
                try:
                    # missing if plugin_restapi is not installed
                    response['url'] = reverse('get_layer_historic_resource', args=[lyrid, featid, version])
                except:
                    pass

        except Exception:
            logger.exception("Error deleting resource")
            response = {'deleted': False}
            pass

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')

@login_required()
def delete_resources(request):
    if request.method == 'POST':
        query_layer = request.POST.get('query_layer')
        workspace = request.POST.get('workspace')
        fid = request.POST.get('fid')
        version = request.POST.get('feat_version_gvol')
        try:
            layer = Layer.objects.get(name=query_layer, datastore__workspace__name=workspace)
            if not utils.can_write_feature(request, layer, fid):
                return HttpResponseForbidden()
            layer_resources = LayerResource.objects.filter(layer_id=layer.id).filter(feature=int(fid))
            pathlist = []
            for resource in layer_resources:
                resource.delete()
                historical_filepath = resource_manager.delete_resource(resource)
                pathlist.append(historical_filepath)
                signals.layerresource_deleted.send(sender=None,
                                               layer=resource.layer,
                                               featid=resource.feature,
                                               resource_id=resource.pk,
                                               version=version,
                                               historical_path=historical_filepath,
                                               user=request.user)
            response = {'deleted': True, 'pathlist': pathlist}

        except Exception as e:
            print(str(e))
            response = {'deleted': False}
            pass

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')


@csrf_exempt
@public_api_throttle()
def describe_layer_config(request):
    if request.method == 'POST':
        lyr = request.POST.get('layer')
        workspace = request.POST.get('workspace')
        try:
            l = Layer.objects.select_related("datastore__workspace__server") \
                    .get(name=lyr, datastore__workspace__name=workspace)
            if utils.can_read_layer(request, l):
                read_roles = utils.get_read_roles(l)
                write_roles = utils.get_write_roles(l)
                layer = {}
                layer['name'] = l.name
                layer['title'] = l.title
                layer['abstract'] = l.abstract
                layer['visible'] = l.visible
                layer['queryable'] = l.queryable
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
                layer['cached'] = l.cached
                layer['single_image'] = l.single_image
                layer['read_roles'] = read_roles
                layer['write_roles'] = write_roles
                layer['public'] = l.public

                try:
                    json_conf = ast.literal_eval(l.conf)
                    layer['conf'] = json.dumps(json_conf)
                except:
                    layer['conf'] = "{\"fields\":[]}"
                    pass

                datastore = Datastore.objects.get(id=l.datastore_id)
                workspace = Workspace.objects.get(id=datastore.workspace_id)

                if datastore.type == 'v_SHP' or datastore.type == 'v_PostGIS':
                    layer['is_vector'] = True
                else:
                    layer['is_vector'] = False

                layer_info = None
                defaultCrs = None
                gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
                if datastore.type == 'e_WMS':
                    (ds_type, layer_info) = gs.getResourceInfo(workspace.name, datastore, l.name, "json")
                    defaultCrs = 'EPSG:4326'
                else:
                    (ds_type, layer_info) = gs.getResourceInfo(workspace.name, datastore, l.name, "json")
                    defaultCrs = layer_info[ds_type]['srs']

                if defaultCrs.split(':')[1] in core_utils.get_supported_crs():
                    epsg = core_utils.get_supported_crs()[defaultCrs.split(':')[1]]
                    layer['crs'] = {
                        'crs': defaultCrs,
                        'units': epsg['units']
                    }

                layer['wms_url'] = core_utils.get_wms_url(workspace)
                layer['wfs_url'] = core_utils.get_wfs_url(workspace)
                #layer['namespace'] = workspace.uri
                layer['namespace'] = core_utils.get_absolute_url(workspace.uri, request.META)
                layer['workspace'] = workspace.name
                layer['metadata'] = core_utils.get_catalog_url(request, l)
                if l.cached:
                    layer['cache_url'] = core_utils.get_cache_url(workspace)
                else:
                    layer['cache_url'] = core_utils.get_wms_url(workspace)



            response = {'layer': layer}


        except Exception as e:
            print(str(e))
            response = {'layer': {}}
            pass

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')

@csrf_exempt
@public_api_throttle()
def describeFeatureType(request):
    if request.method == 'POST':
        lyr = request.POST.get('layer')
        workspace = request.POST.get('workspace')
        try:
            layer = Layer.objects.select_related("datastore__workspace__server") \
                    .get(name=lyr, datastore__workspace__name=workspace)
            if not utils.can_read_layer(request, layer):
                response = {'fields': [], 'error': 'Not authorized'}
                return HttpResponseForbidden(response, content_type='application/json')
            skip_pks = request.POST.get('skip_pks')
            feat_type = _describeFeatureType(layer, skip_pks)
            return HttpResponse(json.dumps(feat_type, indent=4), content_type='application/json')
        except:
            response = {'fields': [], 'error': 'Not found'}
            return HttpResponse(json.dumps(response, indent=4), content_type='application/json')

def _describeFeatureType(layer, skip_pks):
    try:
        params = json.loads(layer.datastore.connection_params)
        host = params['host']
        port = params['port']
        dbname = params['database']
        user = params['user']
        passwd = params['passwd']
        schema = params.get('schema', 'public')


        i = Introspect(database=dbname, host=host, port=port, user=user, password=passwd)
        layer_defs = i.get_fields_info(layer.name, schema)
        geom_defs = i.get_geometry_columns_info(layer.name, schema)
        pk_defs = i.get_pk_columns(layer.name, schema)
        i.close()

        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        expose_pks = gs.datastore_check_exposed_pks(layer.datastore)

        for layer_def in layer_defs:
            for geom_def in geom_defs:
                if layer_def['name'] == geom_def[2]:
                    layer_def['type'] = geom_def[5]
                    layer_def['length'] = geom_def[4]

        for layer_def in layer_defs:
            if not expose_pks or skip_pks == 'true':
                if layer_def['name'] in pk_defs:
                    layer_defs.remove(layer_def)
            enum, multiple = utils.is_field_enumerated(layer, layer_def['name'])
            if enum:
                utils.set_field_enumeration_type(layer_def, multiple=multiple)

        response = {'fields': layer_defs}

    except Exception as e:
        print(str(e))
        response = {'fields': [], 'error': str(e)}
        pass

    return response

def describe_feature_type(lyr, workspace):
    try:
        layer = Layer.objects.get(name=lyr, datastore__workspace__name=workspace)
        params = json.loads(layer.datastore.connection_params)
        schema = params.get('schema', 'public')
        # Prefer source_name (the actual physical DB table name).  Fall back to
        # layer.name if source_name is absent or points to a non-existent table
        # (can happen with older cloned layers whose source_name was not updated).
        source_name = layer.source_name if layer.source_name else layer.name

        i = Introspect(database=params['database'], host=params['host'], port=params['port'], user=params['user'], password=params['passwd'])
        # Use pk_info=True so callers can determine the PK from the returned fields
        # without needing a second round-trip to the database.
        layer_defs = i.get_fields_info(source_name, schema, pk_info=True)
        if not layer_defs and source_name != layer.name:
            # Fallback: source_name does not match any table in this schema
            # (typical for cloned layers created before source_name was fixed).
            source_name = layer.name
            layer_defs = i.get_fields_info(source_name, schema, pk_info=True)
        geom_defs = i.get_geometry_columns_info(source_name, schema)
        i.close()

        for layer_def in layer_defs:
            for geom_def in geom_defs:
                if layer_def['name'] == geom_def[2]:
                    layer_def['type'] = geom_def[5]
                    layer_def['length'] = geom_def[4]
        for layer_def in layer_defs:
            enum, multiple = utils.is_field_enumerated(layer, layer_def['name'])
            if enum:
                utils.set_field_enumeration_type(layer_def, multiple=multiple)

        response = {'fields': layer_defs}


    except Exception as e:
        print(str(e))
        response = {'fields': [], 'error': str(e)}
        pass

    return response

@csrf_exempt
@public_api_throttle()
def describeFeatureTypeWithPk(request):
    if request.method == 'POST':
        lyr = request.POST.get('layer')
        workspace = request.POST.get('workspace')
        try:
            layer = Layer.objects.get(name=lyr, datastore__workspace__name=workspace)
            if not utils.can_read_layer(request, layer):
                response = {'fields': [], 'error': 'Not authorized'}
                return HttpResponseForbidden(response, content_type='application/json')

            params = json.loads(layer.datastore.connection_params)
            host = params['host']
            port = params['port']
            dbname = params['database']
            user = params['user']
            passwd = params['passwd']
            schema = params.get('schema', 'public')
            i = Introspect(database=dbname, host=host, port=port, user=user, password=passwd)
            layer_defs = i.get_fields_info(layer.name, schema)
            geom_defs = i.get_geometry_columns_info(layer.name, schema)
            i.close()

            for layer_def in layer_defs:
                for geom_def in geom_defs:
                    if layer_def['name'] == geom_def[2]:
                        layer_def['type'] = geom_def[5]
                        layer_def['length'] = geom_def[4]

            response = {'fields': layer_defs}


        except Exception as e:
            print(str(e))
            response = {'fields': []}
            pass

        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')



@login_required()
@require_safe
@staff_required
def external_layer_list(request):
    # Los tipos gestionados por plugins (p. ej. capas 3D) tienen su propia sección
    from gvsigol_services.external_layer_types import get_registered_types
    plugin_types = [code for code, h in get_registered_types().items() if h.managed_by_plugin]
    if request.user.is_superuser:
        external_layer_list = Layer.objects.filter(external=True).exclude(type__in=plugin_types).order_by('id')

        response = {
            'external_layers': external_layer_list
        }
        return render(request, 'external_layer_list.html', response)
    else:
        user_roles = auth_backend.get_roles(request)
        external_layer_list = (Layer.objects.filter(created_by=request.user.username, external=True)
            | Layer.objects.filter(layermanagerole__role__in=user_roles, external=True)).exclude(type__in=plugin_types).order_by('id').distinct()
        response = {
            'external_layers': external_layer_list
        }
        return render(request, 'external_layer_list.html', response)


def _parse_external_wms_styles(request):
    raw = request.POST.get('wms_styles')
    if not raw:
        return None
    try:
        styles = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(styles, list):
        return None
    normalized = []
    for i, style in enumerate(styles):
        if not isinstance(style, dict):
            continue
        name = style.get('name')
        if not name:
            continue
        normalized.append({
            'name': name,
            'title': style.get('title') or name,
            'is_default': bool(style.get('is_default')),
            'custom_legend_url': style.get('custom_legend_url') or style.get('legend') or '',
        })
    if not normalized:
        return None
    utils.mark_default_external_wms_style(normalized, request.POST.get('layers'))
    return normalized


def _fetch_external_wms_styles_from_capabilities(url, version, layer_name):
    if not url or not layer_name or layer_name == 'empty':
        return None
    try:
        data = ows_get_capabilities(url, 'WMS', version, layer_name, False)
    except Exception:
        logger.exception('Error fetching WMS styles from capabilities for layer %s', layer_name)
        return None
    if data.get('response') == '500':
        return None
    styles = data.get('styles') or []
    if not styles:
        return None
    return utils.mark_default_external_wms_style(styles, layer_name)


def _default_external_wms_style_from_params(params):
    styles = params.get('styles') or []
    for style in styles:
        if isinstance(style, dict) and style.get('is_default'):
            return (style.get('name') or '').strip()
    for style in styles:
        if isinstance(style, dict):
            name = (style.get('name') or '').strip()
            if name:
                return name
    return ''


def _external_cached_wms_gwc_config(params, native_srs, layer_group_id):
    return {
        'version': (params.get('version') or '1.1.1').strip(),
        'url': (params.get('get_map_url') or params.get('url') or '').strip(),
        'layers': (params.get('layers') or '').strip(),
        'format': (params.get('format') or 'image/png').strip(),
        'default_style': _default_external_wms_style_from_params(params),
        'native_srs': (native_srs or '').strip(),
        'layer_group_id': layer_group_id,
    }


def _external_cached_wms_needs_gwc_reregister(prev_config, new_config, cache_was_enabled, cache_is_enabled):
    if not cache_is_enabled:
        return False
    if not cache_was_enabled:
        return True
    return prev_config != new_config


def _remove_external_wms_wmts_options(params):
    params.pop('wmts_options', None)
    return params


def _mark_external_wms_uncached(layer, params=None):
    if params is None:
        try:
            params = json.loads(layer.external_params or '{}')
        except (json.JSONDecodeError, TypeError):
            params = {}
    _remove_external_wms_wmts_options(params)
    Layer.objects.filter(pk=layer.pk).update(
        cached=False,
        external_params=json.dumps(params),
    )
    layer.cached = False
    layer.external_params = json.dumps(params)
    return params


def _best_effort_delete_external_wms_gwc_layer(layer, server, master_node_url):
    try:
        geowebcache.get_instance().delete_layer(None, layer, server, master_node_url)
        return True
    except Exception:
        logger.warning(
            'Could not delete external cached WMS layer %s from GeoWebCache',
            getattr(layer, 'name', layer),
            exc_info=True,
        )
        return False


def _best_effort_reload_gwc_nodes(server_id):
    try:
        geographic_servers.get_instance().get_server_by_id(server_id).reload_nodes()
        return True
    except Exception:
        logger.warning(
            'Could not reload GeoServer nodes after external WMS cache operation on server %s',
            server_id,
            exc_info=True,
        )
        return False


def _rollback_failed_external_wms_cache(layer, params, server, master_node_url):
    _mark_external_wms_uncached(layer, params)
    _best_effort_delete_external_wms_gwc_layer(layer, server, master_node_url)
    _best_effort_reload_gwc_nodes(server.id)


def _can_edit_external_layer_permissions(request):
    return bool(settings.MANAGE_PERMISSION_UI or request.user.is_superuser)


def _manage_roles_from_post(request):
    return [key[len('manage-usergroup-'):] for key in request.POST if key.startswith('manage-usergroup-')]


# Los decoradores estaban sobre _can_edit_external_layer_permissions (al insertar las funciones
# auxiliares quedaron separados de la vista): el alta de capas externas no exigía iniciar sesión.
@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def external_layer_add(request):
    back_url = reverse('external_layer_list')
    can_manage_permissions = _can_edit_external_layer_permissions(request)
    if request.method == 'POST':
        form = ExternalLayerForm(request, request.POST)
        assigned_manage_roles = _manage_roles_from_post(request)
        roles = utils.get_layer_checked_roles_from_user_input([], [], assigned_manage_roles)

        try:
            url_safety.check_external_layer_post(request.POST)
            is_visible = False
            if 'visible' in request.POST:
                is_visible = True

            cached = False
            if 'cached' in request.POST:
                cached = True

            single_image = False
            if request.POST.get('type') == 'WMS' and 'single_image' in request.POST:
                single_image = True
                cached = False

            detailed_info_enabled = (request.POST.get('detailed_info_enabled') is not None)
            detailed_info_button_title = request.POST.get('detailed_info_button_title')
            # Capas externas: solo HTML, limpio si trae algo peligroso
            detailed_info_html, _changed = detailed_info_utils.sanitize_html(request.POST.get('detailed_info_html'))

            crs_list = []
            for key in request.POST:
                if 'crs_' in key:
                    crs_list.append({
                        'key': key.split('_')[1],
                        'value': request.POST[key]
                    })

            layer_group = LayerGroup.objects.get(id=int(request.POST.get('layer_group')))
            server = Server.objects.get(id=layer_group.server_id)

            abstract = request.POST.get('md-abstract')
            if not abstract:
                abstract =_get_default_abstract("e_", request.POST.get('title'))
            external_layer = Layer()
            external_layer.external = True
            external_layer.public = True
            external_layer.title = request.POST.get('title')
            external_layer.abstract = abstract
            external_layer.layer_group = layer_group
            max_order = layer_group.layer_set.aggregate(Max('order')).get('order__max')
            external_layer.order = max_order + 1 if max_order is not None else external_layer.order
            external_layer.type = request.POST.get('type')
            external_layer.visible = is_visible
            external_layer.queryable = False
            external_layer.cached = cached
            external_layer.single_image = single_image
            external_layer.time_enabled = False
            external_layer.detailed_info_enabled = detailed_info_enabled
            external_layer.detailed_info_button_title = detailed_info_button_title
            external_layer.detailed_info_html = detailed_info_html
            external_layer.created_by = request.user.username
            external_layer.timeout = request.POST.get('timeout')
            
            srs = request.POST.get('srs')
            if srs == '__other__':
                custom_srs = request.POST.get('custom_srs')
                if custom_srs:
                    external_layer.native_srs = custom_srs
            elif srs:
                external_layer.native_srs = srs

            external_layer.save()
            external_layer.name = 'externallayer_' + str(external_layer.id)

            params = {}
            if external_layer.type == 'WMTS' or external_layer.type == 'WMS':
                params['version'] = request.POST.get('version')
                params['url'] = request.POST.get('url')
                params['get_map_url'] = request.POST.get('get_map_url')
                params['cache_url'] = server.getCacheEndpoint()
                params['layers'] = request.POST.get('layers')
                params['format'] = request.POST.get('format')
                params['infoformat'] = request.POST.get('infoformat')

            if external_layer.type == 'WMS':
                wms_styles = _parse_external_wms_styles(request)
                if not wms_styles:
                    wms_styles = _fetch_external_wms_styles_from_capabilities(
                        request.POST.get('url'),
                        request.POST.get('version'),
                        request.POST.get('layers'),
                    )
                if wms_styles:
                    params['styles'] = wms_styles

            if external_layer.type == 'WMTS':
                params['matrixset'] = request.POST.get('matrixset')
                params['tilematrix'] = request.POST.get('tilematrix')
                wmts_options = json.loads(request.POST.get('wmts_options'))
                wmts_options = utils.wmts_options_for_openlayers(
                    wmts_options,
                    params['format'],
                    tilematrixsetname=params.get('matrixset') or None,
                )
                params['wmts_options'] = wmts_options

            if external_layer.type == 'Bing':
                params['key'] = request.POST.get('key')
                params['layers'] = request.POST.get('layers')

            if external_layer.type == 'XYZ' or external_layer.type == 'OSM' or external_layer.type == 'MVT':
                params['url'] = request.POST.get('url')
                params['key'] = request.POST.get('key')

            if external_layer.type == 'MVT':
                external_layer.vector_tile = True
                
                style_file_upload_error = False
                style_url = request.POST.get('style_url')
                style_file = request.FILES.get('style_file')
                
                if style_url:
                    params['style_url'] = style_url
                elif style_file:
                    style_dir = os.path.join(settings.MEDIA_ROOT, 'layer_styles')
                    if not os.path.exists(style_dir):
                        os.makedirs(style_dir, exist_ok=True)
                    
                    style_filename = f'style_{external_layer.id}_{style_file.name}'
                    style_path = os.path.join(style_dir, style_filename)
                    
                    try:
                        with open(style_path, 'wb+') as destination:
                            for chunk in style_file.chunks():
                                destination.write(chunk)
                        
                        if not os.path.exists(style_path) or os.path.getsize(style_path) == 0:
                            raise IOError("The file was not written correctly")
                        
                        style_file_path = os.path.relpath(style_path, settings.MEDIA_ROOT)
                        params['style_file_url'] = reverse("gvsigol_plugin_featureapi:get_mvt_style", kwargs={"lyr_id": external_layer.id, "style_path": style_file_path})
                    except Exception as file_error:
                        logger.exception("Error uploading MVT style file for layer %s", external_layer.id)
                        style_file_upload_error = True
                        file_error_msg = str(file_error)
                        if os.path.exists(style_path):
                            try:
                                os.remove(style_path)
                                logger.info("Deleted empty/corrupted style file: %s", style_path)
                            except Exception as delete_error:
                                logger.warning("Could not delete empty style file %s: %s", style_path, str(delete_error))
                        logger.warning("Layer %s saved without style file. User can update it later. Error: %s", external_layer.id, file_error_msg)
                params['srs'] = external_layer.native_srs
            else:
                external_layer.vector_tile = False

            # Catálogo de mapas base: solo si el formulario lo envía y la capa es la de la entrada
            params.update(basemap_catalog.catalog_params_from_post(request.POST, external_layer.type, params))
            # Efectos de presentación (gris, brillo...): solo si difieren de los de por defecto
            layer_effects.apply_to_params(params, layer_effects.effects_from_post(request.POST))
            external_layer.external_params = json.dumps(params)
            external_layer.save()

            if can_manage_permissions:
                utils.set_external_layer_manage_roles(external_layer, assigned_manage_roles)

            if external_layer.cached:
                if external_layer.type == 'WMS':
                    master_node = geographic_servers.get_instance().get_master_node(server.id)
                    try:
                        geowebcache.get_instance().add_layer(None, external_layer, server, master_node.getUrl(), crs_list)
                        _best_effort_reload_gwc_nodes(server.id)
                        wmts_options_updated = tasks.update_external_cached_wms_wmts_options(
                            Layer.objects.get(pk=external_layer.pk)
                        )
                        if not wmts_options_updated:
                            raise geowebcache.FailedRequestError(
                                -1,
                                'External WMS cached layer could not be registered because wmts_options could not be generated.',
                            )
                    except Exception:
                        logger.exception(
                            'Error registering external WMS layer %s in GeoWebCache. Leaving it uncached.',
                            external_layer.name,
                        )
                        _rollback_failed_external_wms_cache(external_layer, params, server, master_node.getUrl())
                        raise

            if external_layer.type == 'MVT' and style_file_upload_error:
                update_url = reverse('external_layer_update', kwargs={'external_layer_id': external_layer.id})
                return HttpResponseRedirect(update_url + '?style_file_error=1')
            
            return HttpResponseRedirect(back_url)

        except Exception as e:
            logger.exception("Error creating external layer")
            try:
                msg = e.get_message()
            except:
                msg = _("Error: ExternalLayer could not be published")
            form.add_error(None, msg)

    else:
        form = ExternalLayerForm(request)
        form.initial['srs'] = 'EPSG:3857'
        roles = utils.get_all_user_roles_checked_by_layer(None, get_primary_user_role(request))

    return render(request, 'external_layer_add.html', {
        'form': form, 'bing_layers': BING_LAYERS, 'back_url': back_url,
        'roles': roles, 'can_manage_permissions': can_manage_permissions,
        'basemap_catalog': basemap_catalog.picker_data(),
        'basemap_catalog_selected': request.POST.get('catalog_id', '') if request.method == 'POST' else '',
        'layer_effects': layer_effects.form_values(
            {layer_effects.EFFECTS_KEY: layer_effects.effects_from_post(request.POST)}
            if request.method == 'POST' else None),
        'layer_effects_preview': layer_effects.preview_image(),
    })

@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def external_layer_update(request, external_layer_id):
    redirect_to_layergroup = request.GET.get('redirect')
    from_redirect = request.GET.get('from_redirect')
    project_id = request.GET.get('project_id')
    layergroup_id = request.GET.get('layergroup_id')
    external_layer = Layer.objects.get(id=external_layer_id)
    if not utils.can_manage_layer(request, external_layer):
        return forbidden_view(request)
    can_manage_permissions = _can_edit_external_layer_permissions(request)

    # Tipos aportados por plugins (p. ej. 3D Tiles): se editan desde el propio plugin
    from gvsigol_services.external_layer_types import get_handler
    plugin_handler = get_handler(external_layer.type)
    if plugin_handler and plugin_handler.managed_by_plugin:
        edit_url = plugin_handler.admin_edit_url(external_layer)
        if edit_url:
            # Se conservan los parámetros (redirect, layergroup_id, project_id) para volver al origen
            query = request.GET.urlencode()
            return redirect(edit_url + ('?' + query if query else ''))

    if redirect_to_layergroup:
        if from_redirect:
            query_string = '?redirect=' + from_redirect
        else:
            query_string = ''
        if project_id:
            back_url = reverse('layergroup_update_with_project', kwargs={'lgid': layergroup_id, 'project_id': project_id}) + query_string
        else:
            back_url = reverse('layergroup_update', kwargs={'lgid': layergroup_id}) + query_string
    else:
        back_url = reverse('external_layer_list')

    if request.method == 'POST':
        form = ExternalLayerForm(request, request.POST)
        assigned_manage_roles = _manage_roles_from_post(request)
        roles = utils.get_layer_checked_roles_from_user_input([], [], assigned_manage_roles)
        if not layergroup_id:
            layergroup_id = request.POST.get('layer_group')
        try:
            layer_group = LayerGroup.objects.get(id=layergroup_id)
        except LayerGroup.DoesNotExist:
            return not_found_view(request)
        if layer_group.id != external_layer.layer_group_id and not (
                utils.can_manage_layergroup(request, external_layer.layer_group)
                and utils.can_manage_layergroup(request, layer_group)):
            return forbidden_view(request)
        server = Server.objects.get(id=layer_group.server_id)

        try:
            url_safety.check_external_layer_post(request.POST, external_layer.type)
            prev_params = {}
            if external_layer.external_params:
                try:
                    prev_params = json.loads(external_layer.external_params)
                except (json.JSONDecodeError, TypeError):
                    prev_params = {}

            cache_was_enabled = external_layer.cached
            prev_layer_group_id = external_layer.layer_group_id
            prev_native_srs = external_layer.native_srs
            prev_gwc_config = _external_cached_wms_gwc_config(
                prev_params, prev_native_srs, prev_layer_group_id
            )

            is_visible = False
            if 'visible' in request.POST:
                is_visible = True

            cached = False
            if 'cached' in request.POST:
                cached = True

            single_image = False
            if 'single_image' in request.POST:
                single_image = True
                cached = False

            detailed_info_enabled = (request.POST.get('detailed_info_enabled') is not None)
            detailed_info_button_title = request.POST.get('detailed_info_button_title')
            # Capas externas: solo HTML, limpio si trae algo peligroso
            detailed_info_html, _changed = detailed_info_utils.sanitize_html(request.POST.get('detailed_info_html'))

            crs_list = []
            for key in request.POST:
                if 'crs_' in key:
                    crs_list.append({
                        'key': key.split('_')[1],
                        'value': request.POST[key]
                    })

            master_node = geographic_servers.get_instance().get_master_node(server.id)
            if cache_was_enabled and not cached and external_layer.type == 'WMS':
                # Do not let a slow or failing GeoWebCache DELETE leave the layer
                # cached in the database. The viewer must stop treating the layer
                # as WMTS even if GWC cleanup has to be done later.
                _mark_external_wms_uncached(external_layer, prev_params)
                _best_effort_delete_external_wms_gwc_layer(external_layer, server, master_node.getUrl())
                _best_effort_reload_gwc_nodes(server.id)

            external_layer.title = request.POST.get('title')
            external_layer.type = request.POST.get('type')
            external_layer.layer_group = layer_group
            external_layer.visible = is_visible
            if external_layer.type != 'WMS':
                cached = False
                single_image = False
            external_layer.cached = cached
            external_layer.single_image = single_image
            external_layer.detailed_info_enabled = detailed_info_enabled
            external_layer.detailed_info_button_title = detailed_info_button_title
            external_layer.detailed_info_html = detailed_info_html
            external_layer.timeout = request.POST.get('timeout')
            # El resumen se editaba en el formulario pero no se guardaba
            if 'md-abstract' in request.POST:
                external_layer.abstract = request.POST.get('md-abstract') or \
                    _get_default_abstract("e_", external_layer.title)

            layer_md_uuid = request.POST.get('uuid', '').strip()
            core_utils.update_layer_metadata_uuid(external_layer, layer_md_uuid)
            
            srs = request.POST.get('srs')
            if srs == '__other__':
                custom_srs = request.POST.get('custom_srs')
                if custom_srs:
                    external_layer.native_srs = custom_srs
            elif srs:
                external_layer.native_srs = srs
            
            params = {}

            if external_layer.type == 'WMTS' or external_layer.type == 'WMS':
                params['version'] = request.POST.get('version')
                params['url'] = request.POST.get('url')
                params['get_map_url'] = request.POST.get('get_map_url')
                params['cache_url'] = server.getCacheEndpoint()
                params['layers'] = request.POST.get('layers')
                params['format'] = request.POST.get('format')
                params['infoformat'] = request.POST.get('infoformat')
                wms_styles = _parse_external_wms_styles(request)
                if wms_styles is not None:
                    params['styles'] = wms_styles
                elif prev_params.get('styles'):
                    params['styles'] = prev_params['styles']
                elif external_layer.type == 'WMS':
                    fetched_styles = _fetch_external_wms_styles_from_capabilities(
                        request.POST.get('url'),
                        request.POST.get('version'),
                        request.POST.get('layers'),
                    )
                    if fetched_styles:
                        params['styles'] = fetched_styles

            if external_layer.type == 'WMTS':
                params['matrixset'] = request.POST.get('matrixset')
                params['tilematrix'] = request.POST.get('tilematrix')
                try:
                    wmts_options = json.loads(request.POST.get('wmts_options'))
                    wmts_options = utils.wmts_options_for_openlayers(
                        wmts_options,
                        params['format'],
                        tilematrixsetname=params.get('matrixset') or None,
                    )
                    params['wmts_options'] = wmts_options
                except Exception as e:
                    logger.exception("Error updating wmts options")
                    pass

            if external_layer.type == 'WMS':
                if cached and prev_params.get('wmts_options'):
                    params.setdefault('wmts_options', prev_params['wmts_options'])
                if not cached:
                    params.pop('wmts_options', None)

            if external_layer.type == 'Bing':
                params['key'] = request.POST.get('key')
                params['layers'] = request.POST.get('layers')

            if external_layer.type == 'XYZ' or external_layer.type == 'OSM' or external_layer.type == 'MVT':
                params['url'] = request.POST.get('url')
                params['key'] = request.POST.get('key')

            if external_layer.type == 'MVT':
                external_layer.vector_tile = True
                
                style_file_upload_error = False
                style_url = request.POST.get('style_url')
                style_file = request.FILES.get('style_file')
                
                old_params = {}
                if external_layer.external_params:
                    old_params = json.loads(external_layer.external_params)
                old_style_url = old_params.get('style_url', '')
                old_style_file_url = old_params.get('style_file_url', '')
                
                if style_url:
                    is_old_file_url = old_style_url and (old_style_url.startswith('/media/') or old_style_url.startswith(settings.MEDIA_URL))
                    
                    if is_old_file_url:
                        extracted_path = _extract_style_file_path_from_url(style_url, external_layer.id)
                        if extracted_path:
                            params['style_file_url'] = reverse("gvsigol_plugin_featureapi:get_mvt_style", kwargs={"lyr_id": external_layer.id, "style_path": extracted_path})
                            params.pop('style_url', None)
                            if old_style_url and old_style_url != style_url:
                                old_extracted_path = _extract_style_file_path_from_url(old_style_url, external_layer.id)
                                if old_extracted_path and old_extracted_path != extracted_path:
                                    _delete_local_style_file(style_file_path=old_extracted_path)
                        else:
                            # Cambio a URL externa: borrar el archivo local si existe
                            params['style_url'] = style_url
                            params.pop('style_file_url', None)
                            if old_style_url:
                                old_extracted_path = _extract_style_file_path_from_url(old_style_url, external_layer.id)
                                if old_extracted_path:
                                    _delete_local_style_file(style_file_path=old_extracted_path)
                    else:
                        # Verificar si es URL nueva del endpoint o externa
                        extracted_path = _extract_style_file_path_from_url(style_url, external_layer.id)
                        if extracted_path:
                            params['style_file_url'] = style_url
                            params.pop('style_url', None)
                            if old_style_file_url and old_style_file_url != params['style_file_url']:
                                _delete_local_style_file(style_file_url=old_style_file_url, layer_id=external_layer.id)
                        else:
                            # La URL recibida es externa
                            params['style_url'] = style_url
                            params.pop('style_file_url', None)
                            if old_style_file_url:
                                _delete_local_style_file(style_file_url=old_style_file_url, layer_id=external_layer.id)
                            elif old_style_url:
                               # Capa antigua: verificar si old_style_url es de archivo local
                                old_extracted_path = _extract_style_file_path_from_url(old_style_url, external_layer.id)
                                if old_extracted_path:
                                    _delete_local_style_file(style_file_path=old_extracted_path)
                
                elif style_file:
                    if old_style_file_url:
                        _delete_local_style_file(style_file_url=old_style_file_url, layer_id=external_layer.id)
                    elif old_style_url:
                        # Capa antigua: verificar si old_style_url es de archivo local
                        old_extracted_path = _extract_style_file_path_from_url(old_style_url, external_layer.id)
                        if old_extracted_path:
                            old_file_path = os.path.join(settings.MEDIA_ROOT, old_extracted_path)
                            old_file_path = os.path.normpath(old_file_path)
                            if os.path.exists(old_file_path):
                                _delete_local_style_file(style_file_path=old_extracted_path)
                    
                    style_dir = os.path.join(settings.MEDIA_ROOT, 'layer_styles')
                    if not os.path.exists(style_dir):
                        os.makedirs(style_dir, exist_ok=True)
                    
                    style_filename = f'style_{external_layer.id}_{style_file.name}'
                    style_path = os.path.join(style_dir, style_filename)
                    
                    try:
                        with open(style_path, 'wb+') as destination:
                            for chunk in style_file.chunks():
                                destination.write(chunk)
                        
                        if not os.path.exists(style_path) or os.path.getsize(style_path) == 0:
                            raise IOError("The file was not written correctly")
                        
                        style_file_path = os.path.relpath(style_path, settings.MEDIA_ROOT)
                        params['style_file_url'] = reverse("gvsigol_plugin_featureapi:get_mvt_style", kwargs={"lyr_id": external_layer.id, "style_path": style_file_path})
                    except Exception as file_error:
                        logger.exception("Error uploading MVT style file for layer %s", external_layer.id)
                        style_file_upload_error = True
                        file_error_msg = str(file_error)
                        if os.path.exists(style_path):
                            try:
                                os.remove(style_path)
                                logger.info("Deleted empty/corrupted style file: %s", style_path)
                            except Exception as delete_error:
                                logger.warning("Could not delete empty style file %s: %s", style_path, str(delete_error))
                        logger.warning("Layer %s updated without style file. User can try uploading it again. Error: %s", external_layer.id, file_error_msg)
                params['srs'] = external_layer.native_srs
            else:
                external_layer.vector_tile = False

            # Catálogo de mapas base: se conserva mientras la capa siga apuntando al mismo servicio
            params.update(basemap_catalog.catalog_params_from_post(
                request.POST, external_layer.type, params, prev_params))
            # Efectos de presentación: sin la sección en el formulario se conservan los de antes
            layer_effects.apply_to_params(params, layer_effects.effects_from_post(request.POST, prev_params))
            #geographic_servers.get_instance().get_server_by_id(server.id).updateThumbnail(external_layer)
            external_layer.external_params = json.dumps(params)
            external_layer.save()

            if can_manage_permissions:
                utils.set_external_layer_manage_roles(external_layer, assigned_manage_roles)

            if external_layer.cached and external_layer.type == 'WMS':
                new_gwc_config = _external_cached_wms_gwc_config(
                    params, external_layer.native_srs, layer_group.id
                )
                needs_gwc_reregister = _external_cached_wms_needs_gwc_reregister(
                    prev_gwc_config, new_gwc_config, cache_was_enabled, True
                )
                try:
                    if needs_gwc_reregister:
                        geowebcache.get_instance().add_layer(
                            None, external_layer, server, master_node.getUrl(), crs_list
                        )
                        _best_effort_reload_gwc_nodes(server.id)

                    needs_wmts_options = needs_gwc_reregister or not params.get('wmts_options')
                    if needs_wmts_options:
                        wmts_options_updated = tasks.update_external_cached_wms_wmts_options(
                            Layer.objects.get(pk=external_layer.pk)
                        )
                        if not wmts_options_updated:
                            raise geowebcache.FailedRequestError(
                                -1,
                                'External WMS cached layer could not be registered because wmts_options could not be generated.',
                            )
                except Exception:
                    logger.exception(
                        'Error updating external WMS layer %s in GeoWebCache. Leaving it uncached.',
                        external_layer.name,
                    )
                    _rollback_failed_external_wms_cache(external_layer, params, server, master_node.getUrl())
                    raise

            if redirect_to_layergroup:
                # recalculate to_url since layergroup_id may change
                if project_id:
                    to_url = reverse('layergroup_update_with_project', kwargs={'lgid': layergroup_id, 'project_id': project_id}) + query_string
                else:
                    to_url = reverse('layergroup_update', kwargs={'lgid': layergroup_id}) + query_string
            else:
                to_url = back_url

            if external_layer.type == 'MVT' and style_file_upload_error:
                if not redirect_to_layergroup:
                    to_url = reverse('external_layer_update', kwargs={'external_layer_id': external_layer.id})
                return HttpResponseRedirect(to_url + '?style_file_error=1')

            return HttpResponseRedirect(to_url)

        except Exception as e:
            try:
                msg = e.get_message()
            except:
                msg = _("Error: externallayer could not be published")
            form.add_error(None, msg)

            response= {
                'message': msg,
                'form': form,
                'external_layer': external_layer,
                'bing_layers': BING_LAYERS,
                'html': False,
                'redirect_to_layergroup': redirect_to_layergroup,
                'project_id': project_id,
                'layergroup_id': layergroup_id,
                'from_redirect': from_redirect,
                'back_url': back_url,
                'layer_md_uuid': core_utils.get_layer_metadata_uuid(external_layer),
                'roles': roles,
                'can_manage_permissions': can_manage_permissions,
                'plugins_config': core_utils.get_plugins_config(),
                'layer_id': external_layer.id,
            }

    else:
        form = ExternalLayerForm(request, instance=external_layer)
        form.fields['layer_group'].queryset = (utils.get_user_layergroups(request) | LayerGroup.objects.filter(id=external_layer.layer_group_id)).order_by('name').distinct()
        roles = utils.get_all_user_roles_checked_by_layer(external_layer)

        if external_layer.external_params:
            params = json.loads(external_layer.external_params)
            for key in params:
                form.initial[key] = params[key]
            # Si hay style_file_url, mostrarlo en el campo style_url del formulario
            if 'style_file_url' in params and params['style_file_url']:
                form.initial['style_url'] = params['style_file_url']
    
        if external_layer.native_srs:
            from gvsigol_services.forms_services import supported_srs
            srs_codes = [srs[0] for srs in supported_srs]
            if external_layer.native_srs in srs_codes:
                form.initial['srs'] = external_layer.native_srs
            else:
                form.initial['srs'] = '__other__'
                form.initial['custom_srs'] = external_layer.native_srs

        html = True
        if external_layer.detailed_info_html == None or external_layer.detailed_info_html == '' or external_layer.detailed_info_html == 'null':
            html = False

        if layergroup_id:
            form.fields['layer_group'].queryset = form.fields['layer_group'].queryset.filter(id=layergroup_id)
        
        style_file_error_message = None
        if request.GET.get('style_file_error') == '1':
            style_file_error_message = _("The layer was saved successfully, but there was an error uploading the style file. Please try uploading it again.")

        md_uuid = core_utils.get_layer_metadata_uuid(external_layer)
        plugins_config = core_utils.get_plugins_config()
        
        response= {
            'form': form,
            'external_layer': external_layer,
            'bing_layers': BING_LAYERS,
            'html': html,
            'redirect_to_layergroup': redirect_to_layergroup,
            'project_id': project_id,
            'layergroup_id': layergroup_id,
            'from_redirect': from_redirect,
            'back_url': back_url,
            'style_file_error_message': style_file_error_message,
            'layer_md_uuid': md_uuid,
            'roles': roles,
            'can_manage_permissions': can_manage_permissions,
            'plugins_config': plugins_config,
            'layer_id': external_layer.id,
        }

    response['basemap_catalog_entry'] = basemap_catalog.layer_summary(external_layer.external_params)
    try:
        current_params = json.loads(external_layer.external_params) if external_layer.external_params else {}
    except Exception:
        current_params = {}
    if request.method == 'POST':
        # Formulario devuelto con un error: se muestran los efectos que se habían elegido
        current_params = {layer_effects.EFFECTS_KEY: layer_effects.effects_from_post(request.POST, current_params),
                          basemap_catalog.CATALOG_ID_KEY: current_params.get(basemap_catalog.CATALOG_ID_KEY)}
    response['layer_effects'] = layer_effects.form_values(current_params)
    response['layer_effects_preview'] = layer_effects.preview_image(current_params)
    return render(request, 'external_layer_update.html', response)



def _extract_style_file_path_from_url(style_url, layer_id):
    """
    Extrae la ruta del archivo de estilo desde una URL.

    """
    if not style_url:
        return None
    
    endpoint_pattern = f'/{settings.GVSIGOL_PATH}/api/v1/layers/{layer_id}/mvt-style/'
    if endpoint_pattern in style_url:
        path = style_url.split(endpoint_pattern)[1].rstrip('/')
        return path if path else None
    
    if style_url.startswith('/media/'):
        path = style_url.replace('/media/', '')
        return path if path else None
    
    if style_url.startswith(settings.MEDIA_URL):
        path = style_url.replace(settings.MEDIA_URL, '')
        return path if path else None
    
    return None

def _delete_local_style_file(style_file_path=None, style_file_url=None, layer_id=None):
    """
    Elimina archivo(s) de estilo local.
    """
    try:
        if style_file_url:
            extracted_path = _extract_style_file_path_from_url(style_file_url, layer_id if layer_id else 0)
            if extracted_path:
                style_file_path = extracted_path
        
        if style_file_path:
            file_path = os.path.join(settings.MEDIA_ROOT, style_file_path)
            if os.path.exists(file_path):
                os.remove(file_path)
                logger.info(f"Deleted style file: {file_path}")
        elif layer_id:
            style_dir = os.path.join(settings.MEDIA_ROOT, 'layer_styles')
            if os.path.exists(style_dir):
                prefix = f'style_{layer_id}_'
                for filename in os.listdir(style_dir):
                    if filename.startswith(prefix):
                        file_path = os.path.join(style_dir, filename)
                        os.remove(file_path)
                        logger.info(f"Deleted style file: {file_path}")
    except Exception as e:
        if style_file_path:
            logger.warning(f"Error deleting style file {style_file_path}: {str(e)}")
        elif layer_id:
            logger.warning(f"Error deleting style files for layer {layer_id}: {str(e)}")

@login_required()
@require_POST
@staff_required
def external_layer_delete(request, external_layer_id):
    external_layer = Layer.objects.get(id=external_layer_id)
    if not utils.can_manage_layer(request, external_layer):
        return forbidden_view(request)
    try:
        server = Server.objects.get(id=external_layer.layer_group.server_id)
        master_node = geographic_servers.get_instance().get_master_node(server.id)
        if external_layer.cached:
            if external_layer.type == 'WMS':
                geowebcache.get_instance().delete_layer(None, external_layer, server, master_node.getUrl())
            geographic_servers.get_instance().get_server_by_id(server.id).reload_nodes()

        _delete_local_style_file(layer_id=external_layer_id)

        external_layer.delete()
        return redirect('external_layer_list')

    except Exception as e:
        # Solo los errores de GeoServer traen server_message
        server_message = getattr(e, 'server_message', None) or ''
        if server_message:
            if 'Unknown layer' in server_message:
                _delete_local_style_file(layer_id=external_layer_id)
                
                external_layer.delete()
                return redirect('external_layer_list')

        return HttpResponse('Error deleting external_layer: ' + str(e), status=500)


def ows_get_capabilities(url, service, version, layer, remove_extra_params=True):
    if remove_extra_params:
        # remove any param in the query string
        urlObj = urlparse(url)
        url = urlObj.scheme + '://' + urlObj.netloc + urlObj.path

    layers = []
    formats = []
    infoformats = []
    styles = []
    matrixsets = []
    wmts_options = None
    title = ''
    crs_list = None
    get_map_url = url
    matrix = {}

    auth = Authentication(verify=False)
    # Protección SSRF (url_safety): la URL la introduce el usuario y la descarga el servidor
    try:
        url_safety.check_url(url)
    except url_safety.UnsafeUrlError as e:
        return {'response': '500', 'message': str(e)}
    try:
        if service == 'WMS':
            if not version:
                try:
                    response = url_safety.safe_get(url, verify=False, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
                    data = xmltodict.parse(response.content)
                    version = data['WMT_MS_Capabilities']['@version']
                except url_safety.UnsafeUrlError:
                    raise
                except:
                    version = WMS_MAX_VERSION

            print('Add base layer: ' + url+ ', version: ' + version)
            capabilities_xml = url_safety.fetch_bytes(
                url_safety.capabilities_url('WMS', url, version),
                verify=False, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
            wms = WebMapService(url, version=version, xml=capabilities_xml, auth=auth)

            print('Add base layer type ' + wms.identification.type)
            title = wms.identification.title
            matrixsets = []
            layers = list(wms.contents)
            #all_formats = wms.getOperationByName('GetMap').formatOptions
            #for f in all_formats:
            #    if f == 'image/png' or f == 'image/jpeg':
            #        formats.append(f)
            formats.append('image/jpeg')
            formats.append('image/png')
            try:
                all_infoformats = wms.getOperationByName('GetFeatureInfo').formatOptions
                for i_format in all_infoformats:
                    if i_format == 'text/plain' or i_format == 'text/html' or i_format == 'application/json' or i_format == 'application/geojson':
                        infoformats.append(i_format)
            except Exception:
                pass

            get_map_url = wms.getOperationByName('GetMap').methods[0]['url']
            if get_map_url.startswith("http://"):
                get_map_url = "https://" + get_map_url[7:] # avoid mixed origin errors

            lyr = wms.contents.get(layer)
            if not lyr:
                for capabLyrName in wms.contents:
                    # try discarding the workspace
                    layer_parts = capabLyrName.split(":")
                    if len(layer_parts) > 1 and layer_parts[1] == layer:
                        lyr = wms.contents.get(capabLyrName)
                        break
            if lyr:
                for style_name in lyr.styles:
                    style = lyr.styles[style_name]
                    title = style['title'] if style['title'] else style_name
                    style_def = {'name': style_name, 'title':title}
                    if 'legend' in style:
                        style_def['custom_legend_url'] = style['legend']
                    styles.append(style_def)
                utils.mark_default_external_wms_style(styles, layer)
                try:
                    crs_list = lyr.crs_list
                except Exception:
                    # not available in WMS version 1.1.1
                    pass

        elif service == 'WMTS':
            if not version:
                version = WMTS_MAX_VERSION
            capabilities_xml = url_safety.fetch_bytes(
                url_safety.capabilities_url('WMTS', url, version),
                verify=False, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
            wmts = WebMapTileService(url, version=version, xml=capabilities_xml, auth=auth)
            title = wmts.identification.title

            layers = list(wmts.contents)
            if (not layer) and len(layers) > 0:
                layer = layers[0]
            if layer:
                wmts_options = utils.get_wmts_options(wmts, layer)
           
            if layer:
                lyr = wmts.contents.get(layer)
                for lyr_format in lyr.formats:
                    if not lyr_format in formats:
                        if 'image/png' in lyr_format or 'image/jpeg' in lyr_format:
                            formats.append(lyr_format)
                for infoformat in lyr.infoformats:
                    if not infoformat in infoformats:
                        if infoformat == 'text/plain' or infoformat == 'text/html' or infoformat == 'application/json' or infoformat == 'application/geojson':
                            infoformats.append(infoformat)
                for matrixset in lyr.tilematrixsets:
                    if not matrixset in matrixsets:
                        matrixsets.append(matrixset)
                        
                    if hasattr(lyr, 'tilematrixsetlinks') and lyr.tilematrixsetlinks and lyr.tilematrixsetlinks[matrixset]:
                        tilematrixsetlinks = lyr.tilematrixsetlinks[matrixset]
                        if hasattr(tilematrixsetlinks, 'tilematrixlimits'):
                            tilematrixlimits = tilematrixsetlinks.tilematrixlimits
                            if tilematrixlimits and isinstance(tilematrixlimits, dict):
                                matrix[matrixset] = get_json_tilematrix(tilematrixlimits)
                                #print("Tile matrix LINK: " + matrixset + " @ " + str(matrix[matrixset]))

                    if len(matrix) == 0 and hasattr(wmts, 'tilematrixsets') and wmts.tilematrixsets and wmts.tilematrixsets[matrixset]:
                        tilematrixset = wmts.tilematrixsets[matrixset]
                        if hasattr(tilematrixset, 'tilematrix'):
                            tilematrix = tilematrixset.tilematrix
                            if tilematrix and isinstance(tilematrix, dict):
                                matrix[matrixset] = get_json_tilematrix(tilematrix)
                                #print("Tile matrix:" + str(matrix[matrixset]))

                for style_name in lyr.styles:
                    style = lyr.styles[style_name]
                    title = style_name
                    if 'title' in style:
                        title = style['title']
                    style_def = {'name': style_name, 'title':title}
                    if 'legend' in style:
                        style_def['custom_legend_url'] = style['legend']
                    styles.append(style_def)
                for lyr_style in wmts.contents.get(layer).styles:
                    styles.append(lyr_style)

    except Exception as e:
        logger.exception(str(e))
        data = {'response': '500',
            'message':  str(e)}
        return data

    data = {
        'response': '200',
        'version': version,
        'layers': layers,
        'formats': formats,
        'infoformats': infoformats,
        'styles': styles,
        'title': title,
        'matrixsets': matrixsets,
        'crs_list': crs_list,
        'get_map_url': get_map_url,
        'tilematrix' : matrix
    }
    if wmts_options:
        data['wmts_options'] = wmts_options

    return data


def get_json_tilematrix(matrix):
    id = None
    mincol = 0
    minrow = 0
    maxcol = None
    maxrow = None
    result = []
    for i in matrix:
        level = matrix[i]
        if hasattr(level, 'identifier'):
            id = level.identifier
        elif hasattr(level, 'tilematrix'):
            id = level.tilematrix
        if hasattr(level, 'matrixheight') and hasattr(level, 'matrixwidth'):
            maxcol = level.matrixheight - 1
            maxrow = level.matrixwidth - 1
        elif hasattr(level, 'mintilerow') and hasattr(level, 'mintilecol'):
            mincol = level.mintilecol
            minrow = level.mintilerow
            maxcol = level.maxtilecol
            maxrow = level.maxtilerow
        
        # result.append({
        #     'id': id,
        #     'mincol': mincol,
        #     'minrow': minrow,
        #     'maxcol': maxcol,
        #     'maxrow': maxrow
        # })
        result.append(id)

    return result



@require_GET
@public_api_throttle('public_heavy', 'PUBLIC_API_HEAVY_RATE')
def get_capabilities(request):
    url = request.GET.get('url')
    service = request.GET.get('type')
    version = request.GET.get('version')
    layer = request.GET.get('layer')

    data = ows_get_capabilities(url, service, version, layer)
    return HttpResponse(json.dumps(data, indent=4), content_type='application/json')

@login_required()
@require_POST
@staff_required
def get_capabilities_from_url(request):
    url = request.POST.get('url')
    service = request.POST.get('type')
    version = request.POST.get('version')
    layer = request.POST.get('layer')

    data = ows_get_capabilities(url, service, version, layer, False)


    return HttpResponse(json.dumps(data, indent=4), content_type='application/json')


@login_required()
@require_safe
@staff_required
def cache_list(request):

    layer_list = None
    group_list = None
    if request.user.is_superuser:
        layer_list = Layer.objects.filter(cached=True).exclude(type__in=['WMTS', 'XYZ']).order_by('id')
        group_list = LayerGroup.objects.filter(cached=True)
    else:
        user_roles = auth_backend.get_roles(request)
        layer_list = (Layer.objects.filter(created_by=request.user.username, cached=True)
            | Layer.objects.filter(layermanagerole__role__in=user_roles, cached=True)).exclude(type__in=['WMTS', 'XYZ']).order_by('id').distinct()
        group_list = utils.get_user_layergroups(request).filter(cached=True)
    response = {
        'layers': layer_list,
        'groups': group_list
    }
    return render(request, 'cache_list.html', response)

@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def layer_cache_config(request, layer_id):
    layer = Layer.objects.get(id=int(layer_id))
    if not utils.can_manage_layer(request, layer):
        return forbidden_view(request)
    layer_group = LayerGroup.objects.get(id=layer.layer_group.id)
    server = Server.objects.get(id=layer_group.server_id)

    if request.method == 'POST':
        format = request.POST.get('input_format')
        grid_set = request.POST.get('input_grid_set')
        min_x = request.POST.get('min_x')
        min_y = request.POST.get('min_y')
        max_x = request.POST.get('max_x')
        max_y = request.POST.get('max_y')
        number_of_tasks = request.POST.get('input_number_of_task')
        operation_type = request.POST.get('input_operation_type')
        zoom_start = request.POST.get('input_zoom_start')
        zoom_stop = request.POST.get('input_zoom_stop')

        try:
            master_node = geographic_servers.get_instance().get_master_node(server.id)
            master_url = master_node.getUrl()
            if layer.external:
                configured_grid_subsets = geowebcache.get_instance().get_configured_grid_subsets(
                    None, layer, server, master_url
                )
            else:
                # Repair missing GWC tile layer before seed/truncate (same as cached=True flow)
                tasks.ensure_internal_layer_in_gwc(layer)
                configured_grid_subsets = geowebcache.get_instance().get_configured_grid_subsets(
                    layer.datastore.workspace.name, layer, server, master_url
                )
            if grid_set and grid_set not in configured_grid_subsets:
                raise geowebcache.FailedRequestError(
                    -1,
                    "Unknown grid set {grid_set}. Available: {available}".format(
                        grid_set=grid_set,
                        available=', '.join(configured_grid_subsets) or '(none)',
                    ),
                )

            if layer.external:
                if settings.CACHE_OPTIONS['OPERATION_MODE'] == 'ONLY_MASTER':
                    geowebcache.get_instance().execute_cache_operation(None, layer, server, master_url, min_x, min_y, max_x, max_y, grid_set, zoom_start, zoom_stop, format, operation_type, number_of_tasks)

                elif settings.CACHE_OPTIONS['OPERATION_MODE'] == 'ALL_NODES':
                    all_nodes = geographic_servers.get_instance().get_all_nodes(server.id)
                    for n in all_nodes:
                        url = n.getUrl()
                        geowebcache.get_instance().execute_cache_operation(None, layer, server, url, min_x, min_y, max_x, max_y, grid_set, zoom_start, zoom_stop, format, operation_type, number_of_tasks)

            else:
                if settings.CACHE_OPTIONS['OPERATION_MODE'] == 'ONLY_MASTER':
                    geowebcache.get_instance().execute_cache_operation(layer.datastore.workspace.name, layer, server, master_url, min_x, min_y, max_x, max_y, grid_set, zoom_start, zoom_stop, format, operation_type, number_of_tasks)

                elif settings.CACHE_OPTIONS['OPERATION_MODE'] == 'ALL_NODES':
                    all_nodes = geographic_servers.get_instance().get_all_nodes(server.id)
                    for n in all_nodes:
                        url = n.getUrl()
                        geowebcache.get_instance().execute_cache_operation(layer.datastore.workspace.name, layer, server, url, min_x, min_y, max_x, max_y, grid_set, zoom_start, zoom_stop, format, operation_type, number_of_tasks)

            gs = geographic_servers.get_instance().get_server_by_id(server.id)
            #gs.reload_nodes()

            if not layer.external:
                gs.updateBoundingBoxFromData(layer)
                gs.updateThumbnail(layer, 'update')

            return redirect('cache_list')

        except Exception as e:
            error_message = gettext_lazy('Error configuring layer. Cause: {cause}.').format(cause=str(e))
            logger.exception(error_message)
            messages.error(request, error_message)
            response = HttpResponseRedirect(request.path)
            response.status_code = 303
            return response
            #response = HttpResponse(content="", status=303)
            #response["Location"] = request.path
            #return redirect('cache_list')
            #redirect_class = HttpResponsePermanentRedirect if permanent else HttpResponseRedirect
            response = HttpResponseRedirect(request.path)
            response.status_code = 303
            return response

            """
            message = e
            config = None
            tasks = None
            master_node = geographic_servers.get_instance().get_master_node(server.id)
            if layer.external:
                #config = geowebcache.get_instance().get_layer(None, layer, server, master_node.getUrl()).get('wmsLayer')
                tasks = geowebcache.get_instance().get_pending_and_running_tasks(None, layer, server, master_node.getUrl())
            else:
                #config = geowebcache.get_instance().get_layer(layer.datastore.workspace.name, layer, server, master_node.getUrl()).get('GeoServerLayer')
                tasks = geowebcache.get_instance().get_pending_and_running_tasks(layer.datastore.workspace.name, layer, server, master_node.getUrl())

            response = {
                "message": message,
                "layer_id": layer_id,
                "max_zoom_level": list(range(settings.MAX_ZOOM_LEVEL + 1)),
                "grid_subsets": settings.CACHE_OPTIONS['GRID_SUBSETS'],
                "json_grid_subsets": json.dumps(settings.CACHE_OPTIONS['GRID_SUBSETS']),
                "format_choices": getattr(settings, 'SUPPORTED_FORMATS_CHOICES', [(f, f) for f in settings.CACHE_OPTIONS['FORMATS']]),
                "tasks": tasks['long-array-array']
            }

            return render(request, 'layer_cache_config.html', response)

            """


    else:
        try:
            gwc_tasks = None
            master_node = geographic_servers.get_instance().get_master_node(server.id)
            master_url = master_node.getUrl()
            if layer.external:
                grid_subsets = geowebcache.get_instance().get_configured_grid_subsets(
                    None, layer, server, master_url
                )
                gwc_tasks = geowebcache.get_instance().get_pending_and_running_tasks(
                    None, layer, server, master_url
                )
            else:
                ws_name = layer.datastore.workspace.name
                tasks.ensure_internal_layer_in_gwc(layer)
                grid_subsets = geowebcache.get_instance().get_configured_grid_subsets(
                    ws_name, layer, server, master_url
                )
                gwc_tasks = geowebcache.get_instance().get_pending_and_running_tasks(
                    ws_name, layer, server, master_url
                )

            response = {
                "layer": layer,
                "layer_id": layer_id,
                "max_zoom_level": list(range(settings.MAX_ZOOM_LEVEL + 1)),
                "grid_subsets": grid_subsets,
                "json_grid_subsets": json.dumps(grid_subsets),
                "format_choices": getattr(settings, 'SUPPORTED_FORMATS_CHOICES', [(f, f) for f in settings.CACHE_OPTIONS['FORMATS']]),
                "tasks": gwc_tasks['long-array-array'],
                "latlong_extent": layer.latlong_extent,
                "supported_crs": json.dumps(core_utils.get_supported_crs()),
            }

            return render(request, 'layer_cache_config.html', response)
        except Exception as e:
            error_message = gettext_lazy('Error accessing layer. Cause: {cause}.').format(cause=str(e))
            logger.exception(error_message)
            messages.error(request, error_message)
            return redirect('cache_list')

@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def group_cache_config(request, group_id):
    layer_group = LayerGroup.objects.get(id=int(group_id))
    server = Server.objects.get(id=layer_group.server_id)
    if not utils.can_manage_layergroup(request.user, layer_group):
        return forbidden_view(request)
    if request.method == 'POST':
        format = request.POST.get('input_format')
        grid_set = request.POST.get('input_grid_set')
        min_x = request.POST.get('min_x')
        min_y = request.POST.get('min_y')
        max_x = request.POST.get('max_x')
        max_y = request.POST.get('max_y')
        number_of_tasks = request.POST.get('input_number_of_task')
        operation_type = request.POST.get('input_operation_type')
        zoom_start = request.POST.get('input_zoom_start')
        zoom_stop = request.POST.get('input_zoom_stop')

        try:
            master_node = geographic_servers.get_instance().get_master_node(server.id)
            master_url = master_node.getUrl()
            configured_grid_subsets = geowebcache.get_instance().get_group_configured_grid_subsets(
                layer_group, server, master_url
            )
            if grid_set and grid_set not in configured_grid_subsets:
                raise geowebcache.FailedRequestError(
                    -1,
                    "Unknown grid set {grid_set}. Available: {available}".format(
                        grid_set=grid_set,
                        available=', '.join(configured_grid_subsets) or '(none)',
                    ),
                )

            if settings.CACHE_OPTIONS['OPERATION_MODE'] == 'ONLY_MASTER':
                geowebcache.get_instance().execute_group_cache_operation(layer_group, server, master_url, min_x, min_y, max_x, max_y, grid_set, zoom_start, zoom_stop, format, operation_type, number_of_tasks)

            elif settings.CACHE_OPTIONS['OPERATION_MODE'] == 'ALL_NODES':
                all_nodes = geographic_servers.get_instance().get_all_nodes(server.id)
                for n in all_nodes:
                    url = n.getUrl()
                    geowebcache.get_instance().execute_group_cache_operation(layer_group, server, url, min_x, min_y, max_x, max_y, grid_set, zoom_start, zoom_stop, format, operation_type, number_of_tasks)

            gs = geographic_servers.get_instance().get_server_by_id(server.id)
            gs.reload_nodes()
            return redirect('cache_list')

        except Exception as e:
            message = e
            tasks = None
            master_node = geographic_servers.get_instance().get_master_node(server.id)
            master_url = master_node.getUrl()
            grid_subsets = geowebcache.get_instance().get_group_configured_grid_subsets(
                layer_group, server, master_url
            )
            tasks = geowebcache.get_instance().get_group_pending_and_running_tasks(
                layer_group, server, master_url
            )

            response = {
                "message": message,
                "layergroup": layer_group,
                "group_id": group_id,
                "max_zoom_level": list(range(settings.MAX_ZOOM_LEVEL + 1)),
                "grid_subsets": grid_subsets,
                "json_grid_subsets": json.dumps(grid_subsets),
                "format_choices": getattr(settings, 'SUPPORTED_FORMATS_CHOICES', [(f, f) for f in settings.CACHE_OPTIONS['FORMATS']]),
                "tasks": tasks['long-array-array'],
                "supported_crs": json.dumps(core_utils.get_supported_crs()),
            }

            return render(request, 'group_cache_config.html', response)




    else:
        try:
            tasks = None
            master_node = geographic_servers.get_instance().get_master_node(server.id)
            master_url = master_node.getUrl()
            grid_subsets = geowebcache.get_instance().get_group_configured_grid_subsets(
                layer_group, server, master_url
            )
            tasks = geowebcache.get_instance().get_group_pending_and_running_tasks(
                layer_group, server, master_url
            )

            response = {
                "layergroup": layer_group,
                "group_id": group_id,
                "max_zoom_level": list(range(settings.MAX_ZOOM_LEVEL + 1)),
                "grid_subsets": grid_subsets,
                "json_grid_subsets": json.dumps(grid_subsets),
                "format_choices": getattr(settings, 'SUPPORTED_FORMATS_CHOICES', [(f, f) for f in settings.CACHE_OPTIONS['FORMATS']]),
                "tasks": tasks['long-array-array'],
                "supported_crs": json.dumps(core_utils.get_supported_crs()),
            }

            return render(request, 'group_cache_config.html', response)
        except Exception as e:
            error_message = gettext_lazy('Error accessing layer group. Cause: {cause}.').format(cause=str(e))
            logger.exception(error_message)
            messages.error(request, error_message)
            return redirect('cache_list')

@login_required()
@require_POST
@staff_required
def get_cache_tasks(request):
    layer_id = request.POST.get('layer_id')
    layer = Layer.objects.get(id=int(layer_id))
    if not utils.can_manage_layer(request, layer):
        return HttpResponseForbidden()
    layer_group = LayerGroup.objects.get(id=layer.layer_group.id)
    server = Server.objects.get(id=layer_group.server_id)
    master_node = geographic_servers.get_instance().get_master_node(server.id)

    tasks = None
    if layer.external:
        tasks = geowebcache.get_instance().get_pending_and_running_tasks(None, layer, server, master_node.getUrl())
    else:
        tasks = geowebcache.get_instance().get_pending_and_running_tasks(layer.datastore.workspace.name, layer, server, master_node.getUrl())

    return HttpResponse(json.dumps(tasks, indent=4), content_type='application/json')

@login_required()
@require_POST
@staff_required
def get_group_cache_tasks(request):
    group_id = request.POST.get('group_id')
    layer_group = LayerGroup.objects.get(id=int(group_id))
    if not utils.can_manage_layergroup(request.user, layer_group):
        return HttpResponseForbidden()
    server = Server.objects.get(id=layer_group.server_id)
    master_node = geographic_servers.get_instance().get_master_node(server.id)

    tasks = geowebcache.get_instance().get_group_pending_and_running_tasks(layer_group, server, master_node.getUrl())

    return HttpResponse(json.dumps(tasks, indent=4), content_type='application/json')

@login_required()
@require_POST
@staff_required
def kill_all_tasks(request):
    layer_id = request.POST.get('layer_id')
    layer = Layer.objects.get(id=int(layer_id))
    if not utils.can_manage_layer(request, layer):
        return HttpResponseForbidden()
    layer_group = LayerGroup.objects.get(id=layer.layer_group.id)
    server = Server.objects.get(id=layer_group.server_id)
    master_node = geographic_servers.get_instance().get_master_node(server.id)

    if layer.external:
        geowebcache.get_instance().kill_all_tasks(None, layer, server, master_node.getUrl())
    else:
        geowebcache.get_instance().kill_all_tasks(layer.datastore.workspace.name, layer, server, master_node.getUrl())

    geographic_servers.get_instance().get_server_by_id(server.id).reload_nodes()

    return HttpResponse(json.dumps({}, indent=4), content_type='application/json')

@login_required()
@require_POST
@staff_required
def kill_all_group_tasks(request):
    group_id = request.POST.get('group_id')
    layer_group = LayerGroup.objects.get(id=int(group_id))
    if not utils.can_manage_layergroup(request.user, layer_group):
        return HttpResponseForbidden()
    server = Server.objects.get(id=layer_group.server_id)
    master_node = geographic_servers.get_instance().get_master_node(server.id)

    geowebcache.get_instance().kill_all_group_tasks(layer_group, server, master_node.getUrl())

    geographic_servers.get_instance().get_server_by_id(server.id).reload_nodes()

    return HttpResponse(json.dumps({}, indent=4), content_type='application/json')

@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def update_thumbnail(request, layer_id):
    try:
        layer = Layer.objects.get(id=int(layer_id))
        if not utils.can_manage_layer(request, layer):
            return HttpResponse(json.dumps({'success': False}, indent=4), content_type='application/json')
        layer_group = LayerGroup.objects.get(id=layer.layer_group.id)
        server = Server.objects.get(id=layer_group.server_id)
        gs = geographic_servers.get_instance().get_server_by_id(server.id)
        layer = gs.updateThumbnail(layer, 'update')
        return HttpResponse(json.dumps({'success': True, 'updated_thumbnail': layer.thumbnail.url.replace(settings.BASE_URL, '')}, indent=4), content_type='application/json')
    except Exception as e:
        print(str(e))
        return HttpResponse(json.dumps({'success': False}, indent=4), content_type='application/json')


@login_required()
@require_safe
@superuser_required
def service_url_list(request):
    response = {
        'services': list(ServiceUrl.objects.values())
    }
    return render(request, 'service_url_list.html', response)

@login_required()
@superuser_required
@require_http_methods(["GET", "POST", "HEAD"])
def service_url_add(request):
    if request.method == 'POST':
        form = ServiceUrlForm(request.POST)
        if form.is_valid():
            # save it on DB if successfully created
            service_url = ServiceUrl(**form.cleaned_data)
            service_url.save()

            return HttpResponseRedirect(reverse('service_url_list'))

    else:
        form = ServiceUrlForm()

    return render(request, 'service_url_add.html', {'form': form})

@login_required()
@require_POST
@superuser_required
def service_url_delete(request, svid):
    try:
        service_url = ServiceUrl.objects.get(id=svid)
        service_url.delete()
        return HttpResponseRedirect(reverse('service_url_list'))

    except Exception as e:
        print(str(e))
        return HttpResponseNotFound(str(e) )


@login_required()
@superuser_required
def service_url_update(request, svid):
    if request.method == 'POST':
        title = request.POST.get('title')
        type = request.POST.get('type')
        url = request.POST.get('url')

        service_url = ServiceUrl.objects.get(id=int(svid))

        service_url.title = title
        service_url.type = type
        service_url.url = url
        service_url.save()

        return HttpResponseRedirect(reverse('service_url_list'))

    else:
        service_url = ServiceUrl.objects.get(id=int(svid))
        form = ServiceUrlForm(instance=service_url)

        return render(request, 'service_url_update.html', {'svid': svid, 'form': form, 'service_url': service_url})


# ============================================================================
# Connection Views (CRUD)
# ============================================================================

@login_required()
@require_safe
@staff_required
def connection_list(request):
    """Lista las conexiones que el usuario puede gestionar."""
    
    if request.user.is_superuser:
        # Superusuarios ven todas las conexiones
        connections_qs = Connection.objects.all()
    else:
        # Usuarios staff solo ven conexiones que pueden gestionar
        user_roles = auth_backend.get_roles(request.user)
        all_user_roles = list(user_roles) + [request.user.username]
        
        # Obtener IDs de conexiones donde el rol tiene permiso de gestión
        role_connection_ids = ConnectionRole.objects.filter(
            role__in=all_user_roles,
            can_manage=True
        ).values_list('connection_id', flat=True)
        
        connections_qs = Connection.objects.filter(
            Q(allow_all_manage=True) |
            Q(created_by=request.user.username) |
            Q(id__in=role_connection_ids)
        ).distinct()
    
    # Aplicar búsqueda si se proporciona el parámetro 'search'
    search_query = request.GET.get('search', '').strip()
    if search_query:
        connections_qs = connections_qs.filter(
            Q(name__icontains=search_query) |
            Q(description__icontains=search_query) |
            Q(type__icontains=search_query)
        )
    
    # Orden estable para paginación
    connections_qs = connections_qs.order_by('name')
    
    # Paginar antes de procesar
    page_connections, page_ctx = utils.paginate(
        request,
        connections_qs,
        default_page_size=10,
        max_page_size=200,
        page_param="page",
        page_size_param="page_size",
    )
    
    # Añadir atribuciones para visualización (solo página actual)
    for conn in page_connections:
        conn.masked_params = conn.get_masked_params()
        # Contar almacenes de datos que usan esta conexión
        conn.datastore_count = Datastore.objects.filter(connection=conn).count() if hasattr(Datastore, 'connection') else 0
    
    response = {
        'connections': page_connections,
        'request': request,
        'search_query': search_query,
        **page_ctx,  # Agrega paginator/page_obj/page_size/etc al template
    }
    return render(request, 'connection_list.html', response)


@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def connection_add(request):
    """Crear una nueva conexión."""
    # Obtener todos los roles del sistema (excluir roles de sistema)
    all_roles = auth_backend.get_all_roles_details(exclude_system=True)
    
    # Los superusuarios siempre pueden editar permisos
    can_edit_permissions = request.user.is_superuser
    
    if request.method == 'POST':
        form = ConnectionForm(request.POST)
        if form.is_valid():
            try:
                connection = form.save(commit=False)
                connection.connection_params = form.get_connection_params()
                connection.extra_params = form.get_extra_params()
                connection.created_by = request.user.username
                
                # Permisos globales (solo si puede editar permisos)
                if can_edit_permissions:
                    connection.allow_all_datastore = 'allow_all_datastore' in request.POST
                    connection.allow_all_etl = 'allow_all_etl' in request.POST
                    connection.allow_all_manage = 'allow_all_manage' in request.POST
                
                connection.save()
                
                # Guardar permisos por rol (solo si puede editar permisos)
                if can_edit_permissions:
                    for role in all_roles:
                        role_name = role.get('name') if isinstance(role, dict) else str(role)
                        can_datastore = f'role_datastore_{role_name}' in request.POST
                        can_etl = f'role_etl_{role_name}' in request.POST
                        can_manage = f'role_manage_{role_name}' in request.POST
                        
                        if can_datastore or can_etl or can_manage:
                            ConnectionRole.objects.create(
                                connection=connection,
                                role=role_name,
                                can_use_datastore=can_datastore,
                                can_use_etl=can_etl,
                                can_manage=can_manage
                            )
                
                messages.success(request, _('Connection created successfully'))
                return HttpResponseRedirect(reverse('connection_list'))
            except Exception as e:
                logger.exception("Error creating connection")
                form.add_error(None, str(e))
        
        return render(request, 'connection_add.html', {
            'form': form,
            'roles': all_roles,
            'can_edit_permissions': can_edit_permissions
        })
    else:
        form = ConnectionForm()
        return render(request, 'connection_add.html', {
            'form': form,
            'roles': all_roles,
            'can_edit_permissions': can_edit_permissions
        })


@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def connection_update(request, connection_id):
    """Actualizar una conexión existente."""
    try:
        connection = Connection.objects.get(id=connection_id)
    except Connection.DoesNotExist:
        return HttpResponseNotFound(_('Connection not found'))
    
    # Verificar que el usuario tiene permiso para gestionar esta conexión
    user_roles = auth_backend.get_roles(request.user)
    all_user_roles = list(user_roles) + [request.user.username]
    
    can_manage = (
        request.user.is_superuser or
        connection.allow_all_manage or
        connection.created_by == request.user.username or
        connection.roles.filter(role__in=all_user_roles, can_manage=True).exists()
    )
    
    if not can_manage:
        messages.error(request, _('You do not have permission to manage this connection'))
        return HttpResponseRedirect(reverse('connection_list'))
    
    # Los superusuarios pueden editar permisos
    can_edit_permissions = request.user.is_superuser
    
    # Obtener todos los roles del sistema
    all_roles = auth_backend.get_all_roles_details(exclude_system=True)
    
    # Obtener permisos actuales por rol
    current_role_permissions = {}
    for cr in connection.roles.all():
        current_role_permissions[cr.role] = {
            'datastore': cr.can_use_datastore,
            'etl': cr.can_use_etl,
            'manage': cr.can_manage
        }
    
    # Añadir información de permisos a cada rol
    for role in all_roles:
        role_name = role.get('name') if isinstance(role, dict) else str(role)
        perms = current_role_permissions.get(role_name, {})
        if isinstance(role, dict):
            role['datastore_checked'] = perms.get('datastore', False)
            role['etl_checked'] = perms.get('etl', False)
            role['manage_checked'] = perms.get('manage', False)
    
    if request.method == 'POST':
        form = ConnectionUpdateForm(request.POST, instance=connection)
        if form.is_valid():
            try:
                current_params = connection.get_connection_params()
                connection = form.save(commit=False)
                connection.connection_params = form.get_connection_params(current_params)
                connection.extra_params = form.get_extra_params()
                
                # Permisos globales (solo si puede editar permisos)
                if can_edit_permissions:
                    connection.allow_all_datastore = 'allow_all_datastore' in request.POST
                    connection.allow_all_etl = 'allow_all_etl' in request.POST
                    connection.allow_all_manage = 'allow_all_manage' in request.POST
                
                connection.save()
                
                # Actualizar connection_params de los datastores asociados (solo para PostGIS)
                # Y sincronizar con GeoServer
                if connection.type == 'PostGIS':
                    from .models import Datastore
                    datastores = Datastore.objects.filter(connection=connection)
                    if datastores.exists():
                        # Construir los nuevos connection_params para los datastores
                        conn_params = connection.get_connection_params()
                        geoserver_errors = []
                        
                        for ds in datastores:
                            # Mantener el schema del datastore
                            ds_schema = ds.schema or ds.get_schema_name()
                            ds_params = {
                                'host': conn_params.get('host', ''),
                                'port': conn_params.get('port', ''),
                                'database': conn_params.get('database', ''),
                                'user': conn_params.get('user', ''),
                                'passwd': conn_params.get('passwd', ''),
                                'schema': ds_schema,
                            }
                            # Añadir dbtype y otros parámetros de extra_params
                            if connection.extra_params:
                                try:
                                    extra = json.loads(connection.extra_params)
                                    ds_params.update(extra)
                                except:
                                    pass
                            
                            new_connection_params = json.dumps(ds_params)
                            
                            # Sincronizar con GeoServer
                            try:
                                gs = geographic_servers.get_instance().get_server_by_id(ds.workspace.server.id)
                                if gs.updateDatastore(ds.workspace.name, ds.name, ds.description or '', ds.type, new_connection_params):
                                    ds.connection_params = new_connection_params
                                    ds.save()
                                    logger.info(f"Updated datastore '{ds.name}' in GeoServer and database")
                                else:
                                    geoserver_errors.append(ds.name)
                                    logger.error(f"Failed to update datastore '{ds.name}' in GeoServer")
                            except Exception as gs_error:
                                geoserver_errors.append(ds.name)
                                logger.exception(f"Error updating datastore '{ds.name}' in GeoServer: {gs_error}")
                        
                        if geoserver_errors:
                            messages.warning(request, _('Connection updated but some datastores could not be synchronized with GeoServer: ') + ', '.join(geoserver_errors))
                        else:
                            logger.info(f"Updated and synchronized {datastores.count()} datastores linked to connection '{connection.name}'")
                
                # Actualizar roles (solo si puede editar permisos)
                if can_edit_permissions:
                    # Enfoque selectivo: solo modificar los roles que aparecen en all_roles
                    # (los que el formulario puede mostrar). Los ConnectionRole de roles que
                    # no están en all_roles (migrados, eliminados del backend, etc.) se preservan.
                    existing_roles = {
                        cr.role: cr
                        for cr in ConnectionRole.objects.filter(connection=connection)
                    }
                    for role in all_roles:
                        role_name = role.get('name') if isinstance(role, dict) else str(role)
                        can_datastore = f'role_datastore_{role_name}' in request.POST
                        can_etl = f'role_etl_{role_name}' in request.POST
                        can_manage_role = f'role_manage_{role_name}' in request.POST

                        if can_datastore or can_etl or can_manage_role:
                            if role_name in existing_roles:
                                # Actualizar el registro existente
                                cr = existing_roles[role_name]
                                cr.can_use_datastore = can_datastore
                                cr.can_use_etl = can_etl
                                cr.can_manage = can_manage_role
                                cr.save()
                            else:
                                # Crear nuevo registro
                                ConnectionRole.objects.create(
                                    connection=connection,
                                    role=role_name,
                                    can_use_datastore=can_datastore,
                                    can_use_etl=can_etl,
                                    can_manage=can_manage_role
                                )
                        else:
                            # El rol aparece en el formulario pero sin ningún permiso marcado
                            # → eliminar el registro si existía
                            if role_name in existing_roles:
                                existing_roles[role_name].delete()
                    # Los ConnectionRole cuyo role NO está en all_roles quedan intactos
                
                messages.success(request, _('Connection updated successfully'))
                return HttpResponseRedirect(reverse('connection_list'))
            except Exception as e:
                logger.exception("Error updating connection")
                form.add_error(None, str(e))
        
        return render(request, 'connection_update.html', {
            'form': form, 
            'connection_id': connection_id, 
            'connection': connection,
            'roles': all_roles,
            'can_edit_permissions': can_edit_permissions
        })
    else:
        # Cargar datos actuales en el formulario según el tipo de conexión
        params = connection.get_connection_params()
        initial_data = {
            'extra_params': connection.extra_params or '',
        }
        
        conn_type = connection.type
        if conn_type == 'PostGIS':
            initial_data.update({
                'host': params.get('host', ''),
                'port': params.get('port', ''),
                'database': params.get('database', ''),
                'user': params.get('user', ''),
            })
        elif conn_type == 'Oracle':
            # Parsear DSN: "host:port/service"
            dsn = params.get('dsn', '')
            oracle_host = ''
            oracle_port = '1521'
            oracle_service = ''
            if dsn:
                # Formato: host:port/service
                if '/' in dsn:
                    host_port, oracle_service = dsn.split('/', 1)
                else:
                    host_port = dsn
                if ':' in host_port:
                    oracle_host, oracle_port = host_port.split(':', 1)
                else:
                    oracle_host = host_port
            # ETL usa 'username'
            initial_data.update({
                'oracle_user': params.get('username', ''),
                'oracle_host': oracle_host,
                'oracle_port': oracle_port,
                'oracle_service': oracle_service,
            })
        elif conn_type == 'SQLServer':
            # ETL usa nombres con guiones
            initial_data.update({
                'sqlserver_server': params.get('server-sql-server', ''),
                'sqlserver_user': params.get('username-sql-server', ''),
                'sqlserver_database': params.get('db-sql-server', ''),
                'sqlserver_tds_version': params.get('tds-version-sql-server', '7.0'),
            })
        elif conn_type == 'indenova':
            # ETL usa nombres con guiones
            initial_data.update({
                'indenova_domain': params.get('domain', ''),
                'indenova_api_key': params.get('api-key', ''),
                'indenova_client_id': params.get('client-id', ''),
            })
        elif conn_type == 'segex':
            # Soportar tanto 'entity' (nuevo) como 'entities-list' (formato ETL antiguo)
            entity = params.get('entity', '')
            if not entity and 'entities-list' in params and params['entities-list']:
                entity = params['entities-list'][0]
            initial_data.update({
                'segex_domain': params.get('domain', 'PRO'),
                'segex_entity': entity,
                'segex_user': params.get('user', ''),
            })
        elif conn_type == 'sharepoint':
            # ETL usa nombres con guiones
            initial_data.update({
                'sharepoint_tenant_id': params.get('tenant-id', ''),
                'sharepoint_client_id': params.get('client-id', ''),
                'sharepoint_host': params.get('sharepoint-host', ''),
                'sharepoint_site_path': params.get('site-path', ''),
            })
        elif conn_type == 'padron-atm':
            # Soportar variantes del nombre del campo idacceso (la API usa 'idacceso')
            id_acceso = params.get('idacceso', '') or params.get('id_acceso', '') or params.get('idAcceso', '') or params.get('id-acceso', '')
            entorno = (params.get('entorno') or 'PRO').upper()
            if entorno not in ('PRO', 'PRE'):
                entorno = 'PRO'
            initial_data.update({
                'padron_atm_email': params.get('email', ''),
                'padron_atm_id_acceso': id_acceso,
                'padron_atm_entorno': entorno,
            })
        elif conn_type == 'sgarexws':
            initial_data.update({
                'sgarexws_url': params.get('url', ''),
                'sgarexws_username': params.get('username', ''),
            })
        elif conn_type == 'gestiona':
            initial_data.update({
                'gestiona_url': params.get('url', ''),
            })
        elif conn_type == 'api-key':
            initial_data.update({
                'apikey_url': params.get('url', ''),
                'apikey_header': params.get('header', ''),
            })
        
        form = ConnectionUpdateForm(instance=connection, initial=initial_data)
        
        return render(request, 'connection_update.html', {
            'form': form, 
            'connection_id': connection_id, 
            'connection': connection,
            'can_edit_permissions': can_edit_permissions,
            'roles': all_roles
        })


@login_required()
@require_POST
@superuser_required
def connection_delete(request, connection_id):
    """Eliminar una conexión."""
    try:
        connection = Connection.objects.get(id=connection_id)
        force_cascade = request.POST.get('force_cascade', 'false') == 'true'
        
        # Verificar que no hay almacenes de datos usando esta conexión
        if hasattr(Datastore, 'connection'):
            datastores = Datastore.objects.filter(connection=connection)
            datastore_count = datastores.count()
            
            if datastore_count > 0:
                if not force_cascade:
                    messages.error(request, _('Cannot delete connection. It is being used by {0} datastore(s).').format(datastore_count))
                    return HttpResponseRedirect(reverse('connection_list'))
                
                # Eliminación en cascada: borrar todos los datastores y sus recursos
                logger.info(f"Eliminando conexión {connection.name} en cascada con {datastore_count} datastores")
                
                for ds in datastores:
                    try:
                        gs = geographic_servers.get_instance().get_server_by_id(ds.workspace.server.id)
                        
                        # Eliminar del servidor geográfico
                        try:
                            gs.deleteDatastore(ds.workspace, ds, delete_schema=False)
                        except Exception as e:
                            logger.warning(f"Error eliminando datastore {ds.name} de GeoServer: {e}")
                        
                        # Eliminar elementos del datastore (layers, triggers, topología)
                        utils.delete_datastore_elements(ds, gs=gs)
                        logger.info(f"  ✓ Datastore {ds.name} eliminado")
                        
                    except Exception as e:
                        logger.error(f"  ✗ Error eliminando datastore {ds.name}: {e}")
        
        # Eliminar triggers de conexión asociados
        ConnectionTrigger.objects.filter(connection=connection).delete()
        
        connection.delete()
        messages.success(request, _('Connection and all associated resources deleted successfully'))
        
    except Connection.DoesNotExist:
        messages.error(request, _('Connection not found'))
    except Exception as e:
        logger.exception("Error deleting connection")
        messages.error(request, str(e))
    
    return HttpResponseRedirect(reverse('connection_list'))


@login_required()
@require_safe
@superuser_required
def connection_info_api(request, connection_id):
    """API para obtener información de una conexión (conteo de datastores y layers)."""
    try:
        connection = Connection.objects.get(id=connection_id)
        
        datastore_count = 0
        layer_count = 0
        
        if hasattr(Datastore, 'connection'):
            datastores = Datastore.objects.filter(connection=connection)
            datastore_count = datastores.count()
            
            for ds in datastores:
                layer_count += Layer.objects.filter(datastore=ds).count()
        
        return JsonResponse({
            'id': connection.id,
            'name': connection.name,
            'datastore_count': datastore_count,
            'layer_count': layer_count
        })
        
    except Connection.DoesNotExist:
        return JsonResponse({'error': _('Connection not found')}, status=404)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)


@login_required()
@require_POST
@superuser_required
def connection_test(request):
    """Probar una conexión a base de datos o API."""
    try:
        conn_type = request.POST.get('type', 'PostGIS')
        
        if conn_type in ('PostGIS', 'PostgreSQL'):
            try:
                user = request.POST.get('user', '')
                password = request.POST.get('password', '')
                host = request.POST.get('host', '')
                port = request.POST.get('port', '')
                database = request.POST.get('database', '')
                conn = psycopg2.connect(
                    user=user,
                    password=password,
                    host=host,
                    port=port,
                    database=database
                )
                conn.close()
                return JsonResponse({'success': True, 'message': _('Connection successful')})
            except Exception as e:
                return JsonResponse({'success': False, 'error': str(e)})
        
        elif conn_type == 'Oracle':
            try:
                import cx_Oracle
                dsn = request.POST.get('dsn', '')
                conn = cx_Oracle.connect(
                    request.POST.get('username', ''),
                    request.POST.get('password', ''),
                    dsn
                )
                conn.close()
                return JsonResponse({'success': True, 'message': _('Connection successful')})
            except Exception as e:
                return JsonResponse({'success': False, 'error': str(e)})
        
        elif conn_type == 'SQLServer':
            try:
                import pymssql
                conn = pymssql.connect(
                    server=request.POST.get('server-sql-server', ''),
                    user=request.POST.get('username-sql-server', ''),
                    password=request.POST.get('password-sql-server', ''),
                    database=request.POST.get('db-sql-server', ''),
                    tds_version=request.POST.get('tds-version-sql-server', '7.0')
                )
                conn.close()
                return JsonResponse({'success': True, 'message': _('Connection successful')})
            except Exception as e:
                return JsonResponse({'success': False, 'error': str(e)})
        
        elif conn_type == 'sharepoint':
            try:
                import requests as req
                tenant_id = request.POST.get('tenant-id', '')
                client_id = request.POST.get('client-id', '')
                client_secret = request.POST.get('client-secret', '')
                sharepoint_host = request.POST.get('sharepoint-host', '')
                site_path = request.POST.get('site-path', '')
                
                # Obtener token
                token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
                data = {
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "scope": "https://graph.microsoft.com/.default",
                    "grant_type": "client_credentials"
                }
                response = req.post(token_url, data=data)
                if response.status_code != 200:
                    return JsonResponse({'success': False, 'error': f'Token error: {response.text}'})
                
                access_token = response.json().get("access_token")
                
                # Verificar acceso al sitio
                headers = {"Authorization": f"Bearer {access_token}"}
                url = f"https://graph.microsoft.com/v1.0/sites/{sharepoint_host}:{site_path}"
                response = req.get(url, headers=headers)
                
                if response.status_code == 200:
                    return JsonResponse({'success': True, 'message': _('Connection successful')})
                else:
                    return JsonResponse({'success': False, 'error': f'Site access error: {response.text}'})
            except Exception as e:
                return JsonResponse({'success': False, 'error': str(e)})
        
        elif conn_type == 'indenova':
            try:
                import requests as req
                domain = request.POST.get('domain', '').strip()
                if domain and not domain.startswith(('http://', 'https://')):
                    domain = 'https://' + domain
                domain = domain.rstrip('/')
                api_key = request.POST.get('api-key', '')
                
                url = f"{domain}/api/rest/process/v1/process/list?idsection=27"
                headers = {'esigna-auth-api-key': api_key}
                response = req.get(url, headers=headers)
                
                if response.status_code == 200:
                    return JsonResponse({'success': True, 'message': _('Connection successful')})
                else:
                    return JsonResponse({'success': False, 'error': f'API error: {response.status_code}'})
            except Exception as e:
                return JsonResponse({'success': False, 'error': str(e)})
        
        elif conn_type == 'segex':
            try:
                import requests as req
                import hashlib
                import base64
                from datetime import datetime
                
                domain = request.POST.get('domain', 'PRO')
                user = request.POST.get('user', '')
                password = request.POST.get('password', '')
                entity = request.POST.get('entity', '')
                
                if not entity:
                    return JsonResponse({'success': False, 'error': _('Entity is required for testing SEGEX connection')})
                
                # Hash de la contraseña según el formato SEGEX
                # 1. Obtener fecha UTC actual
                utc = datetime.utcnow()
                utc_text = utc.strftime('%Y%m%d%H%M%S')
                # 2. Concatenar con password y hacer SHA256
                hash_input = (utc_text + password).encode('utf-8')
                hash_bytes = hashlib.sha256(hash_input).digest()
                # 3. Convertir a base64
                hash_base64 = base64.b64encode(hash_bytes).decode()
                # 4. Concatenar fecha UTC al inicio
                ws_seg_pass = utc_text + hash_base64
                
                # URL base según dominio y entidad
                if domain == 'PRE':
                    base_url = f'https://pre-{entity}.sedipualba.es/apisegex/'
                else:
                    base_url = f'https://{entity}.sedipualba.es/apisegex/'
                
                url = f"{base_url}Georef/ListTiposGeoref?wsSegUser={user}&wsSegPass={ws_seg_pass}&idEntidad={entity}"
                response = req.get(url)
                
                if response.status_code == 200:
                    return JsonResponse({'success': True, 'message': _('Connection successful')})
                else:
                    return JsonResponse({'success': False, 'error': f'API error: {response.status_code}'})
            except Exception as e:
                return JsonResponse({'success': False, 'error': str(e)})
        
        elif conn_type == 'padron-atm':
            try:
                import requests as req
                # Construir credenciales como las espera la API
                credenciales = {
                    'email': request.POST.get('email', ''),
                    'password': request.POST.get('password', ''),
                    'idacceso': request.POST.get('idacceso', '')
                }
                entorno = (request.POST.get('entorno') or 'PRO').upper()
                if entorno == 'PRE':
                    base_url = 'https://pre-pmcloudserver.atm-maggioli.es'
                else:
                    base_url = 'https://pmcloudserver.atm-maggioli.es'
                url_auth = f"{base_url}/api/auth/login"
                response = req.post(url_auth, json=credenciales)
                
                if response.status_code == 200:
                    data = response.json()
                    token = data.get("accesstoken", {}).get("token")
                    if token:
                        return JsonResponse({'success': True, 'message': _('Connection successful')})
                    else:
                        return JsonResponse({'success': False, 'error': 'No token received'})
                else:
                    return JsonResponse({'success': False, 'error': f'API error: {response.status_code} - {response.text}'})
            except Exception as e:
                return JsonResponse({'success': False, 'error': str(e)})

        elif conn_type == 'sgarexws':
            try:
                import requests as req
                base_url = (request.POST.get('url', '') or '').strip().rstrip('/')
                username = (request.POST.get('username', '') or '').strip()
                password = request.POST.get('password', '') or ''
                connection_id = request.POST.get('connection_id')
                if not password and connection_id:
                    try:
                        conn_obj = Connection.objects.get(pk=int(connection_id))
                        if conn_obj.type == 'sgarexws':
                            saved = json.loads(conn_obj.connection_params or '{}')
                            password = saved.get('password') or ''
                    except (ValueError, Connection.DoesNotExist, json.JSONDecodeError, TypeError):
                        password = ''
                if not base_url or not username:
                    return JsonResponse({'success': False, 'error': _('URL and username are required')})
                login_url = base_url + '/login'
                response = req.post(
                    login_url,
                    json={'username': username, 'password': password},
                    headers={'Content-Type': 'application/json', 'accept': 'application/json'},
                    verify=False,
                    timeout=30,
                )
                if response.status_code != 200:
                    return JsonResponse({'success': False, 'error': f'HTTP {response.status_code}: {response.text[:500]}'})
                try:
                    body = response.json()
                except ValueError:
                    return JsonResponse({'success': False, 'error': _('Invalid JSON response from login')})
                resultado = (body or {}).get('resultado') or {}
                if resultado.get('codigo') == '1':
                    return JsonResponse({'success': True, 'message': _('Connection successful')})
                desc = resultado.get('descripcion') or body
                return JsonResponse({'success': False, 'error': str(desc)})
            except Exception as e:
                return JsonResponse({'success': False, 'error': str(e)})

        elif conn_type == 'gestiona':
            try:
                import requests as req
                base_url = (request.POST.get('url', '') or '').strip().rstrip('/')
                access_token = request.POST.get('access-token', '') or ''
                connection_id = request.POST.get('connection_id')
                if not access_token and connection_id:
                    try:
                        conn_obj = Connection.objects.get(pk=int(connection_id))
                        if conn_obj.type == 'gestiona':
                            saved = json.loads(conn_obj.connection_params or '{}')
                            access_token = saved.get('access-token') or ''
                    except (ValueError, Connection.DoesNotExist, json.JSONDecodeError, TypeError):
                        access_token = ''
                if not base_url or not access_token:
                    return JsonResponse({'success': False, 'error': _('URL and Access Token are required')})
                test_url = base_url + '/rest/files?max-results=1'
                response = req.get(
                    test_url,
                    headers={
                        'User-agent': 'gvSIG Online/2.6.1',
                        'content-type': 'application/json',
                        'X-Gestiona-Access-Token': access_token,
                    },
                    verify=False,
                    timeout=30,
                )
                if response.status_code in (200, 204):
                    return JsonResponse({'success': True, 'message': _('Connection successful')})
                return JsonResponse({
                    'success': False,
                    'error': f'HTTP {response.status_code}: {response.text[:500]}'
                })
            except Exception as e:
                return JsonResponse({'success': False, 'error': str(e)})
        
        elif conn_type == 'api-key':
            # Una petición GET a la URL con la clave en su cabecera. Muchos servicios responden 404 en la raíz:
            # solo 401/403 indican que la clave no vale.
            try:
                import requests as req
                url = (request.POST.get('url', '') or '').strip()
                header = (request.POST.get('header', '') or '').strip()
                key = request.POST.get('key', '') or ''
                connection_id = request.POST.get('connection_id')
                if not key and connection_id:
                    try:
                        conn_obj = Connection.objects.get(pk=int(connection_id))
                        if conn_obj.type == 'api-key':
                            key = json.loads(conn_obj.connection_params or '{}').get('key') or ''
                    except (ValueError, Connection.DoesNotExist, json.JSONDecodeError, TypeError):
                        key = ''
                if not url or not header or not key:
                    return JsonResponse({'success': False, 'error': _('URL, header name and key are required')})
                if not url.lower().startswith(('http://', 'https://')):
                    return JsonResponse({'success': False, 'error': _('The URL must start with http:// or https://')})
                response = req.get(url, headers={'User-Agent': 'gvSIG Online', 'Accept': 'application/json',
                                                 header: key},
                                   timeout=15, allow_redirects=False)
                if response.status_code in (401, 403):
                    return JsonResponse({'success': False,
                                         'error': _('The service rejects the key (HTTP %(status)s)')
                                         % {'status': response.status_code}})
                if response.status_code >= 500:
                    return JsonResponse({'success': False, 'error': 'HTTP %s' % response.status_code})
                return JsonResponse({'success': True, 'message': _('Connection successful')})
            except Exception as e:
                return JsonResponse({'success': False, 'error': str(e)})

        else:
            return JsonResponse({'success': False, 'error': _('Connection type not supported for testing')})
    
    except Exception as e:
        logger.exception("Error testing connection")
        return JsonResponse({'success': False, 'error': str(e)})


@login_required()
@require_GET
@superuser_required
def connection_config(request, connection_id):
    """
    Vista de configuración de una conexión.
    Muestra pestañas con diferentes opciones (triggers, etc.)
    Solo disponible para conexiones PostGIS.
    """
    try:
        connection = Connection.objects.get(id=connection_id)
        
        # Solo permitir para conexiones PostGIS
        if connection.type != 'PostGIS':
            messages.error(request, _('Configuration is only available for PostGIS connections'))
            return HttpResponseRedirect(reverse('connection_list'))
        
        # El trigger de sistema "Histórico de cambios" siempre está disponible
        ConnectionTrigger.ensure_history_trigger(connection, request.user.username)

        # Obtener triggers de esta conexión
        triggers = list(ConnectionTrigger.objects.filter(connection=connection).order_by('name'))
        for trigger in triggers:
            trigger.deletable = trigger.can_be_deleted_by(request.user)
        
        # Obtener otras conexiones PostGIS para la opción de duplicar triggers
        # Excluir la conexión actual
        other_connections = Connection.objects.filter(type='PostGIS').exclude(id=connection_id).order_by('name')
        
        return render(request, 'connection_config.html', {
            'connection': connection,
            'triggers': triggers,
            'other_connections': other_connections,
        })
        
    except Connection.DoesNotExist:
        messages.error(request, _('Connection not found'))
        return HttpResponseRedirect(reverse('connection_list'))


@login_required()
@superuser_required
def connection_trigger_add(request, connection_id):
    """
    Vista para añadir un nuevo trigger a una conexión.
    """
    
    try:
        connection = Connection.objects.get(id=connection_id)
        
        if connection.type != 'PostGIS':
            messages.error(request, _('Triggers are only available for PostGIS connections'))
            return HttpResponseRedirect(reverse('connection_list'))
        
        # Obtener esquemas disponibles (nombres de datastores)
        available_schemas = list(Datastore.objects.filter(connection=connection).values_list('name', flat=True).distinct())
        
        if request.method == 'POST':
            name = request.POST.get('name', '').strip()
            description = request.POST.get('description', '').strip()
            timing = request.POST.get('timing', 'AFTER')
            events = request.POST.getlist('events')  # Lista de eventos seleccionados
            sql_code = request.POST.get('sql_code', '').strip()
            scope = request.POST.get('scope', 'global')
            # Obtener esquemas del campo JSON
            schemas_json = request.POST.get('schemas_json', '[]')
            try:
                schemas = json.loads(schemas_json) if schemas_json else []
            except:
                schemas = []
            is_calculated_field = request.POST.get('is_calculated_field') == '1'
            
            # Validaciones
            if not name:
                return render(request, 'connection_trigger_add.html', {
                    'connection': connection,
                    'available_schemas': available_schemas,
                    'selected_schemas': schemas,
                    'trigger_events': events,
                    'error_message': _('Name is required'),
                })
            
            if ConnectionTrigger.objects.filter(connection=connection, name=name).exists():
                return render(request, 'connection_trigger_add.html', {
                    'connection': connection,
                    'available_schemas': available_schemas,
                    'selected_schemas': schemas,
                    'trigger_events': events,
                    'error_message': _('A trigger with this name already exists'),
                })
            
            if not sql_code:
                return render(request, 'connection_trigger_add.html', {
                    'connection': connection,
                    'available_schemas': available_schemas,
                    'selected_schemas': schemas,
                    'trigger_events': events,
                    'error_message': _('SQL code is required'),
                })
            
            if not events:
                return render(request, 'connection_trigger_add.html', {
                    'connection': connection,
                    'available_schemas': available_schemas,
                    'selected_schemas': schemas,
                    'trigger_events': events,
                    'error_message': _('At least one event must be selected'),
                })
            
            # Obtener permisos
            allow_all = request.POST.get('allow_all') == '1'
            allowed_roles = request.POST.getlist('allowed_roles')
            
            # Crear trigger
            trigger = ConnectionTrigger.objects.create(
                connection=connection,
                name=name,
                description=description,
                timing=timing,
                event=','.join(events),  # Guardar como string separado por comas
                sql_code=sql_code,
                scope=scope,
                schemas=json.dumps(schemas) if scope == 'schemas' and schemas else None,
                is_calculated_field=is_calculated_field,
                allow_all=allow_all,
                created_by=request.user.username,
            )
            
            # Guardar permisos por rol si no es allow_all
            if not allow_all and allowed_roles:
                from .models import ConnectionTriggerRole
                for role in allowed_roles:
                    ConnectionTriggerRole.objects.create(trigger=trigger, role=role)
            
            messages.success(request, _('Trigger created successfully'))
            return HttpResponseRedirect(reverse('connection_config', args=[connection_id]))
        
        # GET - mostrar formulario
        compatible_datastores = Datastore.objects.filter(connection=connection)
        all_roles = auth_backend.get_all_roles_details(exclude_system=True)
        
        return render(request, 'connection_trigger_add.html', {
            'connection': connection,
            'available_schemas': available_schemas,
            'selected_schemas': [],
            'trigger_events': ['INSERT'],  # Por defecto INSERT
            'compatible_datastores': compatible_datastores,
            'available_roles': [r['name'] for r in all_roles] if all_roles else [],
            'selected_roles': [],
        })
        
    except Connection.DoesNotExist:
        messages.error(request, _('Connection not found'))
        return HttpResponseRedirect(reverse('connection_list'))


@login_required()
@superuser_required
def connection_trigger_update(request, connection_id, trigger_id):
    """
    Vista para editar un trigger existente.
    """
    
    try:
        connection = Connection.objects.get(id=connection_id)
        trigger = ConnectionTrigger.objects.get(id=trigger_id, connection=connection)
        
        if connection.type != 'PostGIS':
            messages.error(request, _('Triggers are only available for PostGIS connections'))
            return HttpResponseRedirect(reverse('connection_list'))
        
        # Obtener esquemas disponibles
        available_schemas = list(Datastore.objects.filter(connection=connection).values_list('name', flat=True).distinct())
        selected_schemas = trigger.get_schemas_list()
        
        if request.method == 'POST' and trigger.is_history:
            # El disparador de histórico es de solo lectura: se puede ver y duplicar
            messages.error(request, _('The change history trigger cannot be edited'))
            return HttpResponseRedirect(reverse('connection_trigger_update', args=[connection.id, trigger.id]))

        if request.method == 'POST':
            name = request.POST.get('name', '').strip()
            description = request.POST.get('description', '').strip()
            timing = request.POST.get('timing', 'AFTER')
            events = request.POST.getlist('events')  # Lista de eventos seleccionados
            sql_code = request.POST.get('sql_code', '').strip()
            scope = request.POST.get('scope', 'global')
            # Obtener esquemas del campo JSON
            schemas_json = request.POST.get('schemas_json', '[]')
            try:
                schemas = json.loads(schemas_json) if schemas_json else []
            except:
                schemas = []
            is_calculated_field = request.POST.get('is_calculated_field') == '1'
            if trigger.is_history:
                # El histórico siempre va en los tres eventos, después y por sentencia
                timing = ConnectionTrigger.TIMING_AFTER
                events = ['INSERT', 'UPDATE', 'DELETE']
                is_calculated_field = False
            
            # Validaciones
            if not name:
                return render(request, 'connection_trigger_add.html', {
                    'connection': connection,
                    'trigger': trigger,
                    'available_schemas': available_schemas,
                    'selected_schemas': schemas,
                    'trigger_events': events,
                    'error_message': _('Name is required'),
                })
            
            # Verificar nombre único (excepto el actual)
            if name != trigger.name and ConnectionTrigger.objects.filter(connection=connection, name=name).exists():
                return render(request, 'connection_trigger_add.html', {
                    'connection': connection,
                    'trigger': trigger,
                    'available_schemas': available_schemas,
                    'selected_schemas': schemas,
                    'trigger_events': events,
                    'error_message': _('A trigger with this name already exists'),
                })
            
            if not sql_code:
                return render(request, 'connection_trigger_add.html', {
                    'connection': connection,
                    'trigger': trigger,
                    'available_schemas': available_schemas,
                    'selected_schemas': schemas,
                    'trigger_events': events,
                    'error_message': _('SQL code is required'),
                })
            
            if not events:
                return render(request, 'connection_trigger_add.html', {
                    'connection': connection,
                    'trigger': trigger,
                    'available_schemas': available_schemas,
                    'selected_schemas': schemas,
                    'trigger_events': events,
                    'error_message': _('At least one event must be selected'),
                })
            
            # Detectar si cambió algo que afecta al trigger en la BD
            new_event = ','.join(events)
            trigger_definition_changed = (
                trigger.name != name or
                trigger.timing != timing or
                trigger.event != new_event or
                trigger.sql_code != sql_code
            )
            
            # Si hay cambios, primero desinstalar los triggers existentes CON LOS VALORES ACTUALES
            layer_triggers = []
            if trigger_definition_changed:
                layer_triggers = list(LayerConnectionTrigger.objects.filter(trigger=trigger, is_installed=True))
                for layer_trigger in layer_triggers:
                    success_uninstall, msg_uninstall = layer_trigger.uninstall()
                    if not success_uninstall:
                        logger.warning(f"Could not uninstall old trigger for layer {layer_trigger.layer.name}: {msg_uninstall}")
            
            # Obtener permisos
            allow_all = request.POST.get('allow_all') == '1'
            allowed_roles = request.POST.getlist('allowed_roles')
            
            # Ahora actualizar el trigger con los nuevos valores
            trigger.name = name
            trigger.description = description
            trigger.timing = timing
            trigger.event = new_event  # Guardar como string separado por comas
            trigger.sql_code = sql_code
            trigger.scope = scope
            trigger.schemas = json.dumps(schemas) if scope == 'schemas' and schemas else None
            trigger.is_calculated_field = is_calculated_field
            trigger.allow_all = allow_all
            trigger.save()
            
            # Actualizar permisos por rol
            from .models import ConnectionTriggerRole
            trigger.trigger_roles.all().delete()  # Eliminar roles anteriores
            if not allow_all and allowed_roles:
                for role in allowed_roles:
                    ConnectionTriggerRole.objects.create(trigger=trigger, role=role)
            
            # Si hubo cambios, reinstalar los triggers con los NUEVOS valores
            reinstall_errors = []
            if trigger_definition_changed and layer_triggers:
                for layer_trigger in layer_triggers:
                    # Refrescar el objeto para obtener los nuevos valores del trigger
                    layer_trigger.refresh_from_db()
                    success_install, msg_install = layer_trigger.install()
                    if not success_install:
                        reinstall_errors.append(f"{layer_trigger.layer.name}: {msg_install}")
                        logger.error(f"Could not reinstall trigger for layer {layer_trigger.layer.name}: {msg_install}")
                
                if reinstall_errors:
                    messages.warning(request, _('Trigger updated but some layer triggers could not be reinstalled: ') + '; '.join(reinstall_errors))
                else:
                    messages.success(request, _('Trigger updated and reinstalled in %(count)d layer(s)') % {'count': len(layer_triggers)})
            else:
                messages.success(request, _('Trigger updated successfully'))
            
            return HttpResponseRedirect(reverse('connection_config', args=[connection_id]))
        
        # GET - mostrar formulario con datos
        compatible_datastores = trigger.get_compatible_datastores()
        all_roles = auth_backend.get_all_roles_details(exclude_system=True)
        selected_roles = trigger.get_allowed_roles()
        
        return render(request, 'connection_trigger_add.html', {
            'connection': connection,
            'trigger': trigger,
            'available_schemas': available_schemas,
            'selected_schemas': selected_schemas,
            'trigger_events': trigger.get_events_list(),  # Lista de eventos del trigger
            'compatible_datastores': compatible_datastores,
            'available_roles': [r['name'] for r in all_roles] if all_roles else [],
            'selected_roles': selected_roles,
        })
        
    except Connection.DoesNotExist:
        messages.error(request, _('Connection not found'))
        return HttpResponseRedirect(reverse('connection_list'))
    except ConnectionTrigger.DoesNotExist:
        messages.error(request, _('Trigger not found'))
        return HttpResponseRedirect(reverse('connection_config', args=[connection_id]))


@login_required()
@require_GET
@superuser_required
def connection_datastores_api(request, connection_id):
    """
    API para obtener datastores de una conexión, filtrados opcionalmente por esquemas.
    """
    from gvsigol_services.models import Datastore
    
    try:
        connection = Connection.objects.get(id=connection_id)
        
        scope = request.GET.get('scope', 'global')
        schemas_str = request.GET.get('schemas', '')
        
        datastores = Datastore.objects.filter(connection=connection)
        
        if scope == 'schemas' and schemas_str:
            schemas = [s.strip() for s in schemas_str.split(',') if s.strip()]
            if schemas:
                datastores = datastores.filter(name__in=schemas)
        
        return JsonResponse({
            'datastores': [{'id': ds.id, 'name': ds.name} for ds in datastores]
        })
        
    except Connection.DoesNotExist:
        return JsonResponse({'error': _('Connection not found')}, status=404)


@login_required()
@superuser_required
def connection_triggers_api(request, connection_id, trigger_id=None):
    """
    API REST para gestionar triggers de una conexión.
    GET: Listar triggers o obtener uno específico
    POST: Crear nuevo trigger
    PUT: Actualizar trigger existente
    DELETE: Eliminar trigger
    """
    from gvsigol_services.models import ConnectionTrigger
    
    try:
        connection = Connection.objects.get(id=connection_id)
        
        # Solo permitir para conexiones PostGIS
        if connection.type != 'PostGIS':
            return JsonResponse({'error': _('Triggers are only available for PostGIS connections')}, status=400)
        
        if request.method == 'GET':
            if trigger_id:
                # Obtener un trigger específico
                trigger = ConnectionTrigger.objects.get(id=trigger_id, connection=connection)
                return JsonResponse({
                    'id': trigger.id,
                    'name': trigger.name,
                    'description': trigger.description,
                    'event': trigger.event,
                    'timing': trigger.timing,
                    'sql_code': trigger.sql_code,
                    'is_calculated_field': trigger.is_calculated_field,
                    'kind': trigger.kind,
                    'created_by': trigger.created_by,
                    'created_at': trigger.created_at.isoformat(),
                    'updated_at': trigger.updated_at.isoformat(),
                })
            else:
                # Listar todos los triggers
                triggers = ConnectionTrigger.objects.filter(connection=connection).order_by('name')
                return JsonResponse({
                    'triggers': [{
                        'id': t.id,
                        'name': t.name,
                        'description': t.description,
                        'event': t.event,
                        'timing': t.timing,
                        'is_calculated_field': t.is_calculated_field,
                        'kind': t.kind,
                    } for t in triggers]
                })
        
        elif request.method == 'POST':
            # Crear nuevo trigger
            import json
            data = json.loads(request.body)
            
            # Validar nombre único
            if ConnectionTrigger.objects.filter(connection=connection, name=data['name']).exists():
                return JsonResponse({'error': _('A trigger with this name already exists')}, status=400)
            
            trigger = ConnectionTrigger.objects.create(
                connection=connection,
                name=data['name'],
                description=data.get('description', ''),
                event=data['event'],
                timing=data['timing'],
                sql_code=data['sql_code'],
                is_calculated_field=data.get('is_calculated_field', False),
                created_by=request.user.username,
            )
            
            return JsonResponse({
                'success': True,
                'id': trigger.id,
                'message': _('Trigger created successfully')
            })
        
        elif request.method == 'PUT':
            # Actualizar trigger existente
            if not trigger_id:
                return JsonResponse({'error': _('Trigger ID is required')}, status=400)
            
            import json
            data = json.loads(request.body)
            
            trigger = ConnectionTrigger.objects.get(id=trigger_id, connection=connection)
            if trigger.is_history:
                return JsonResponse({'error': _('The change history trigger cannot be edited')}, status=403)
            
            # Validar nombre único si cambió
            if data['name'] != trigger.name and ConnectionTrigger.objects.filter(connection=connection, name=data['name']).exists():
                return JsonResponse({'error': _('A trigger with this name already exists')}, status=400)
            
            trigger.name = data['name']
            trigger.description = data.get('description', '')
            trigger.event = data['event']
            trigger.timing = data['timing']
            trigger.sql_code = data['sql_code']
            trigger.is_calculated_field = data.get('is_calculated_field', False)
            trigger.save()
            
            return JsonResponse({
                'success': True,
                'message': _('Trigger updated successfully')
            })
        
        elif request.method == 'DELETE':
            # Eliminar trigger
            if not trigger_id:
                return JsonResponse({'error': _('Trigger ID is required')}, status=400)
            
            trigger = ConnectionTrigger.objects.get(id=trigger_id, connection=connection)
            if not trigger.can_be_deleted_by(request.user):
                # El de la conexión del sistema no se borra; las copias en BD externas,
                # solo un superusuario (se quita de sus capas; las tablas se conservan)
                return JsonResponse({'error': _('The change history trigger cannot be deleted')}, status=403)
            
            # Desinstalar de todas las capas donde está aplicado
            layer_triggers = LayerConnectionTrigger.objects.filter(trigger=trigger)
            uninstall_errors = []
            for layer_trigger in layer_triggers:
                if layer_trigger.is_installed:
                    success, message = layer_trigger.uninstall()
                    if not success:
                        uninstall_errors.append(f"{layer_trigger.layer.name}: {message}")
                        logger.warning(f"Could not uninstall trigger from layer {layer_trigger.layer.name}: {message}")
                # Eliminar la asignación
                layer_trigger.delete()
            
            if trigger.is_history:
                # La función del histórico de esta copia (las tablas se conservan)
                layer_history.drop_function(trigger)

            # Eliminar el trigger de la conexión
            trigger.delete()
            
            if uninstall_errors:
                return JsonResponse({
                    'success': True,
                    'warning': _('Trigger deleted but some layer triggers could not be uninstalled: ') + '; '.join(uninstall_errors),
                    'message': _('Trigger deleted')
                })
            
            return JsonResponse({
                'success': True,
                'message': _('Trigger deleted successfully')
            })
        
        else:
            return JsonResponse({'error': _('Method not allowed')}, status=405)
    
    except Connection.DoesNotExist:
        return JsonResponse({'error': _('Connection not found')}, status=404)
    except ConnectionTrigger.DoesNotExist:
        return JsonResponse({'error': _('Trigger not found')}, status=404)
    except Exception as e:
        logger.exception("Error in trigger API")
        return JsonResponse({'error': str(e)}, status=500)


@login_required()
@require_POST
@staff_required
def connection_trigger_duplicate(request):
    """
    Duplica un trigger a otra conexión.
    POST: trigger_id, target_connection_id
    """
    from gvsigol_services.models import ConnectionTrigger, ConnectionTriggerRole
    
    try:
        trigger_id = request.POST.get('trigger_id')
        target_connection_id = request.POST.get('target_connection_id')
        
        if not trigger_id or not target_connection_id:
            return JsonResponse({'error': _('Missing required parameters')}, status=400)
        
        # Obtener el trigger origen
        source_trigger = ConnectionTrigger.objects.get(id=int(trigger_id))
        target_connection = Connection.objects.get(id=int(target_connection_id))
        
        # Solo permitir para conexiones PostGIS
        if target_connection.type != 'PostGIS':
            return JsonResponse({'error': _('Triggers are only available for PostGIS connections')}, status=400)
        
        # Verificar que el usuario puede usar el trigger origen
        if not source_trigger.can_use(request.user):
            return JsonResponse({'error': _('You do not have permission to duplicate this trigger')}, status=403)
        
        # Verificar que el usuario puede gestionar la conexión destino
        user_roles = auth_backend.get_roles(request.user)
        all_user_roles = list(user_roles) + [request.user.username]
        can_manage_target = (
            request.user.is_superuser or
            target_connection.allow_all_manage or
            target_connection.created_by == request.user.username or
            target_connection.roles.filter(role__in=all_user_roles, can_manage=True).exists()
        )
        
        if not can_manage_target:
            return JsonResponse({'error': _('You do not have permission to manage the target connection')}, status=403)
        
        # Generar nombre único para el trigger duplicado
        base_name = source_trigger.name
        new_name = base_name
        counter = 1
        while ConnectionTrigger.objects.filter(connection=target_connection, name=new_name).exists():
            new_name = f"{base_name}_{counter}"
            counter += 1
        
        # Si el scope es "schemas", verificar cuáles existen en la conexión destino
        new_scope = source_trigger.scope
        new_schemas = source_trigger.schemas
        if source_trigger.scope == 'schemas':
            # Obtener los esquemas (datastores) disponibles en la conexión destino
            target_schemas = set(Datastore.objects.filter(
                connection=target_connection
            ).values_list('name', flat=True))
            
            # Filtrar solo los esquemas que existen en la conexión destino
            source_schemas = source_trigger.get_schemas_list()
            matching_schemas = [s for s in source_schemas if s in target_schemas]
            
            if matching_schemas:
                new_schemas = json.dumps(matching_schemas)
            else:
                new_schemas = '[]'  # Ningún esquema coincide, dejar vacío
        
        # Crear el trigger duplicado
        new_trigger = ConnectionTrigger.objects.create(
            connection=target_connection,
            name=new_name,
            description=source_trigger.description,
            timing=source_trigger.timing,
            event=source_trigger.event,
            scope=new_scope,
            schemas=new_schemas,
            is_calculated_field=source_trigger.is_calculated_field,
            sql_code=source_trigger.sql_code,
            allow_all=source_trigger.allow_all,
            kind=source_trigger.kind,
            created_by=request.user.username,
        )
        
        # Duplicar los roles si los tiene
        for source_role in source_trigger.trigger_roles.all():
            ConnectionTriggerRole.objects.create(
                trigger=new_trigger,
                role=source_role.role
            )
        
        return JsonResponse({
            'success': True,
            'id': new_trigger.id,
            'name': new_trigger.name,
            'message': _('Trigger duplicated successfully')
        })
    
    except ConnectionTrigger.DoesNotExist:
        return JsonResponse({'error': _('Source trigger not found')}, status=404)
    except Connection.DoesNotExist:
        return JsonResponse({'error': _('Target connection not found')}, status=404)
    except Exception as e:
        logger.exception("Error duplicating trigger")
        return JsonResponse({'error': str(e)}, status=500)


@login_required()
@require_POST
@staff_required
def layer_trigger_assign(request):
    """
    Asigna un trigger de conexión a una capa.
    Si el trigger es de campo calculado, también se especifica el campo destino.
    """
    try:
        layer_id = request.POST.get('layer_id')
        trigger_id = request.POST.get('trigger_id')
        field_name = request.POST.get('field_name') or None  # Puede ser vacío/None
        
        if not layer_id or not trigger_id:
            return JsonResponse({'error': _('Missing required parameters')}, status=400)
        
        layer = Layer.objects.get(id=int(layer_id))
        trigger = ConnectionTrigger.objects.get(id=int(trigger_id))
        
        # Verificar permisos
        if not utils.can_manage_layer(request, layer):
            return JsonResponse({'error': _('Permission denied')}, status=403)
        
        # Verificar que el trigger pertenece a la conexión del datastore de la capa
        if not layer.datastore or not layer.datastore.connection:
            return JsonResponse({'error': _('Layer has no associated connection')}, status=400)
        
        if trigger.connection != layer.datastore.connection:
            return JsonResponse({'error': _('Trigger does not belong to the layer connection')}, status=400)
        
        # Si es campo calculado, el campo es obligatorio
        if trigger.is_calculated_field and not field_name:
            return JsonResponse({'error': _('Field name is required for calculated field triggers')}, status=400)

        if trigger.is_calculated_field and field_name:
            enum = LayerFieldEnumeration.objects.filter(layer=layer, field=field_name).first()
            field_type = None
            if enum:
                field_type = 'multiple_enumeration' if enum.multiple else 'enumeration'
            if field_type:
                conflict = utils.get_field_calculation_conflict(
                    field_type, trigger.name, trigger.description)
                if conflict:
                    return JsonResponse({'error': conflict}, status=400)
        
        # Verificar que el campo no esté ya usado por otro trigger calculado
        if trigger.is_calculated_field and field_name:
            if LayerConnectionTrigger.objects.filter(
                layer=layer,
                field_name=field_name,
                trigger__is_calculated_field=True
            ).exists():
                return JsonResponse({'error': _('This field is already assigned to another calculated field trigger')}, status=400)
        
        # Verificar que no existe ya una asignación de este trigger a esta capa
        if LayerConnectionTrigger.objects.filter(layer=layer, trigger=trigger).exists():
            return JsonResponse({'error': _('This trigger is already assigned to this layer')}, status=400)
        
        # Crear la asignación
        layer_trigger = LayerConnectionTrigger.objects.create(
            layer=layer,
            trigger=trigger,
            field_name=field_name,
            created_by=request.user.username,
            is_enabled=True
        )
        
        # Instalar el trigger en la base de datos
        success, message = layer_trigger.install()
        
        if not success:
            # Si falla la instalación, eliminar la asignación
            layer_trigger.delete()
            # Detectar si es un error de sintaxis SQL
            is_syntax_error = any(kw in message.lower() for kw in ('syntax error', 'error at or near', 'parse error'))
            return JsonResponse({
                'error': message,
                'error_type': 'syntax_error' if is_syntax_error else 'install_error'
            }, status=400)
        
        return JsonResponse({
            'success': True,
            'id': layer_trigger.id,
            'installed': True,
            'message': _('Trigger assigned and installed successfully')
        })
        
    except Layer.DoesNotExist:
        return JsonResponse({'error': _('Layer not found')}, status=404)
    except ConnectionTrigger.DoesNotExist:
        return JsonResponse({'error': _('Trigger not found')}, status=404)
    except Exception as e:
        logger.exception("Error assigning trigger to layer")
        return JsonResponse({'error': str(e)}, status=500)


@login_required()
@require_POST
@staff_required
def layer_trigger_remove(request):
    """
    Elimina la asignación de un trigger a una capa.
    Desinstala el trigger de la base de datos antes de eliminar.
    """
    try:
        assignment_id = request.POST.get('id')
        
        if not assignment_id:
            return JsonResponse({'error': _('Missing assignment ID')}, status=400)
        
        layer_trigger = LayerConnectionTrigger.objects.get(id=int(assignment_id))
        
        # Verificar permisos sobre la capa
        if not utils.can_manage_layer(request, layer_trigger.layer):
            return JsonResponse({'error': _('Permission denied')}, status=403)
        
        # Verificar permisos sobre el trigger (solo superusers o usuarios con permiso pueden quitar)
        if not layer_trigger.trigger.can_use(request.user):
            return JsonResponse({'error': _('You do not have permission to remove this trigger')}, status=403)
        
        # Desinstalar el trigger de la base de datos
        if layer_trigger.is_installed:
            success, message = layer_trigger.uninstall()
            if not success:
                logger.warning(f"Could not uninstall trigger: {message}")
        
        layer_trigger.delete()
        
        return JsonResponse({
            'success': True,
            'message': _('Trigger removed successfully')
        })
        
    except LayerConnectionTrigger.DoesNotExist:
        return JsonResponse({'error': _('Assignment not found')}, status=404)
    except Exception as e:
        logger.exception("Error removing trigger from layer")
        return JsonResponse({'error': str(e)}, status=500)


@login_required()
@require_POST
@staff_required
def layer_trigger_history_config(request):
    """
    Guarda la retención (días) del histórico de cambios de una capa. Vacío = sin límite.
    Con purge=true aplica la retención en el momento.
    """
    from gvsigol_services import layer_history
    try:
        layer_trigger = LayerConnectionTrigger.objects.select_related('layer', 'trigger').get(
            id=int(request.POST.get('id')))
    except (TypeError, ValueError, LayerConnectionTrigger.DoesNotExist):
        return JsonResponse({'error': _('Assignment not found')}, status=404)
    if not layer_trigger.trigger.is_history:
        return JsonResponse({'error': _('This trigger is not a change history trigger')}, status=400)
    if not utils.can_manage_layer(request, layer_trigger.layer):
        return JsonResponse({'error': _('Permission denied')}, status=403)
    raw = (request.POST.get('retention_days') or '').strip()
    if raw == '':
        retention = None
    else:
        try:
            retention = int(raw)
            if retention < 1:
                raise ValueError()
        except ValueError:
            return JsonResponse({'error': _('Retention must be a positive number of days')}, status=400)
    layer_trigger.retention_days = retention
    layer_trigger.save(update_fields=['retention_days'])
    purged = 0
    try:
        if retention and request.POST.get('purge', 'false').lower() == 'true':
            purged = layer_history.purge(layer_trigger)
        stats = layer_history.history_stats(layer_trigger)
    except Exception as e:
        logger.exception("Error applying history retention")
        return JsonResponse({'error': str(e)}, status=500)
    return JsonResponse({
        'success': True,
        'retention_days': retention,
        'purged': purged,
        'rows': stats['rows'] if stats else 0,
        'size': stats['size'] if stats else 0,
    })


@login_required()
@require_POST
@staff_required
def layer_trigger_toggle(request):
    """
    Habilita o deshabilita un trigger asignado a una capa.
    A diferencia de remove, esto solo activa/desactiva el trigger en la BBDD
    sin eliminar la función ni la asignación.
    """
    try:
        assignment_id = request.POST.get('id')
        enabled = request.POST.get('enabled', 'true').lower() == 'true'
        
        if not assignment_id:
            return JsonResponse({'error': _('Missing assignment ID')}, status=400)
        
        layer_trigger = LayerConnectionTrigger.objects.get(id=int(assignment_id))
        
        # Verificar permisos sobre la capa
        if not utils.can_manage_layer(request, layer_trigger.layer):
            return JsonResponse({'error': _('Permission denied')}, status=403)
        
        # Verificar permisos sobre el trigger
        if not layer_trigger.trigger.can_use(request.user):
            return JsonResponse({'error': _('You do not have permission to modify this trigger')}, status=403)
        
        if enabled:
            # Habilitar el trigger en la BBDD
            if layer_trigger.is_installed:
                success, message = layer_trigger.enable()
                if not success:
                    return JsonResponse({'error': message}, status=500)
            else:
                # Si no estaba instalado, instalarlo
                success, message = layer_trigger.install()
                if not success:
                    return JsonResponse({'error': message}, status=500)
            
            layer_trigger.is_enabled = True
            layer_trigger.save()
            
            return JsonResponse({
                'success': True,
                'is_enabled': True,
                'message': _('Trigger enabled successfully')
            })
        else:
            # Deshabilitar el trigger en la BBDD (no elimina la función)
            if layer_trigger.is_installed:
                success, message = layer_trigger.disable()
                if not success:
                    return JsonResponse({'error': message}, status=500)
            
            layer_trigger.is_enabled = False
            layer_trigger.save()
            
            return JsonResponse({
                'success': True,
                'is_enabled': False,
                'message': _('Trigger disabled successfully')
            })
        
    except LayerConnectionTrigger.DoesNotExist:
        return JsonResponse({'error': _('Assignment not found')}, status=404)
    except Exception as e:
        logger.exception("Error toggling trigger state")
        return JsonResponse({'error': str(e)}, status=500)


@login_required()
@require_POST
@staff_required
def field_add_with_trigger(request):
    """
    Crea un nuevo campo en la capa Y le asigna un trigger de conexión.
    Todo en una sola operación atómica.
    """
    try:
        field_name = request.POST.get('field_name')
        field_type = request.POST.get('field_type', 'double')
        layer_id = request.POST.get('layer_id')
        trigger_id = request.POST.get('trigger_id')
        
        if not field_name or not layer_id or not trigger_id:
            return JsonResponse({'error': _('Missing required parameters')}, status=400)
        
        layer = Layer.objects.get(id=int(layer_id))
        trigger = ConnectionTrigger.objects.get(id=int(trigger_id))
        
        # Verificar permisos
        if not utils.can_manage_layer(request, layer):
            return JsonResponse({'error': _('Permission denied')}, status=403)
        
        # Verificar que el trigger pertenece a la conexión del datastore de la capa
        if not layer.datastore or not layer.datastore.connection:
            return JsonResponse({'error': _('Layer has no associated connection')}, status=400)
        
        if trigger.connection != layer.datastore.connection:
            return JsonResponse({'error': _('Trigger does not belong to the layer connection')}, status=400)
        
        # Verificar que es un trigger de campo calculado
        if not trigger.is_calculated_field:
            return JsonResponse({'error': _('Selected trigger is not a calculated field trigger')}, status=400)

        conflict = utils.get_field_calculation_conflict(
            field_type, trigger.name, trigger.description)
        if conflict:
            return JsonResponse({'error': conflict}, status=400)
        
        # Verificar que el campo no esté ya usado por otro trigger calculado
        if LayerConnectionTrigger.objects.filter(
            layer=layer,
            field_name=field_name,
            trigger__is_calculated_field=True
        ).exists():
            return JsonResponse({'error': _('This field is already assigned to another calculated field trigger')}, status=400)
        
        # Verificar que no existe ya una asignación de este trigger a esta capa
        if LayerConnectionTrigger.objects.filter(layer=layer, trigger=trigger).exists():
            return JsonResponse({'error': _('This trigger is already assigned to this layer')}, status=400)
        
        # 1. Crear el campo en la base de datos
        try:
            i, params = layer.datastore.connection.get_db_connection()
            if i is None:
                return JsonResponse({'error': _('Could not connect to database')}, status=500)
            
            schema = layer.datastore.get_schema_name()
            table = layer.source_name if layer.source_name else layer.name
            
            # Mapear tipo de campo
            db_type = field_type
            if field_type == 'double':
                db_type = 'double precision'
            elif field_type == 'character_varying':
                db_type = 'character varying(255)'
            
            # Crear el campo: add_column(schema, table_name, column_name, sql_type)
            i.add_column(schema, table, field_name, db_type)
            i.conn.commit()
            i.close()
            layer_history.log_layer_columns(layer)
            
        except Exception as e:
            logger.exception("Error creating field")
            return JsonResponse({'error': _('Error creating field: ') + str(e)}, status=500)
        
        # 2. Crear la asignación del trigger
        layer_trigger = LayerConnectionTrigger.objects.create(
            layer=layer,
            trigger=trigger,
            field_name=field_name,
            created_by=request.user.username,
            is_enabled=True
        )
        
        # 3. Instalar el trigger en la base de datos
        success, message = layer_trigger.install()
        
        if not success:
            # Si falla la instalación, eliminar la asignación (el campo ya está creado)
            layer_trigger.delete()
            is_syntax_error = any(kw in message.lower() for kw in ('syntax error', 'error at or near', 'parse error'))
            return JsonResponse({
                'success': False,
                'error': message,
                'error_type': 'syntax_error' if is_syntax_error else 'install_error',
                'field_created': True
            }, status=400)
        
        return JsonResponse({
            'success': True,
            'field_name': field_name,
            'trigger_id': layer_trigger.id,
            'message': _('Field created and trigger assigned successfully')
        })
        
    except Layer.DoesNotExist:
        return JsonResponse({'error': _('Layer not found')}, status=404)
    except ConnectionTrigger.DoesNotExist:
        return JsonResponse({'error': _('Trigger not found')}, status=404)
    except Exception as e:
        logger.exception("Error in field_add_with_trigger")
        return JsonResponse({'error': str(e)}, status=500)


@login_required()
@require_GET
@staff_required
def connection_schemas(request, connection_id):
    """Obtener los esquemas disponibles en una conexión."""
    try:
        logger.debug(f"Getting schemas for connection_id: {connection_id}")
        connection = Connection.objects.get(id=connection_id)
        logger.debug(f"Connection found: {connection.name}, type: {connection.type}")
        
        # Verificar permisos de acceso a la conexión para datastores
        can_manage_conn = False
        if not request.user.is_superuser:
            user_roles = auth_backend.get_roles(request.user)
            # Incluir el username del usuario en la lista de roles para buscar (migración automática)
            all_user_roles = list(user_roles) + [request.user.username]
            has_access = (
                connection.allow_all_datastore or  # Permiso global para datastores
                connection.created_by == request.user.username or
                connection.roles.filter(role__in=all_user_roles, can_use_datastore=True).exists()
            )
            if not has_access:
                logger.warning(f"Access denied for user {request.user.username} to connection {connection.name}")
                return JsonResponse({'success': False, 'error': _('Access denied')})

            # Comprobar si tiene permiso de gestión sobre la conexión
            can_manage_conn = (
                connection.allow_all_manage or
                connection.created_by == request.user.username or
                connection.roles.filter(role__in=all_user_roles, can_manage=True).exists()
            )
        else:
            can_manage_conn = True  # superusuario siempre puede gestionar

        logger.debug(f"Fetching schemas for connection: {connection.name}")
        schemas = connection.get_schemas()
        logger.debug(f"Schemas found: {schemas}")

        # Filtrar los esquemas según permisos:
        # - Superusuario o usuario con can_manage: ve todos los esquemas
        # - Resto (can_use_datastore sin can_manage): solo ve su propio esquema ds_<username>
        #   (puede escribir un nombre nuevo gracias al campo tags de Select2)
        if not can_manage_conn:
            user_schema = utils.get_datastore_name(request.user.username)
            schemas = [s for s in schemas if s == user_schema]
            logger.debug(f"Schemas filtered for non-manager user {request.user.username}: {schemas}")

        return JsonResponse({'success': True, 'schemas': schemas})
    except Connection.DoesNotExist:
        logger.error(f"Connection not found: {connection_id}")
        return JsonResponse({'success': False, 'error': _('Connection not found')})
    except Exception as e:
        logger.exception(f"Error getting schemas for connection {connection_id}")
        return JsonResponse({'success': False, 'error': str(e)})


@login_required()
@require_GET
@staff_required
def connection_list_for_etl(request):
    """
    Endpoint para obtener conexiones filtradas por permisos ETL.
    Se usa desde el plugin ETL para cargar conexiones disponibles.
    
    Query params:
    - type: Filtrar por tipo de conexión (opcional)
    - category: 'database' o 'api' (opcional)
    """
    try:
        conn_type = request.GET.get('type', '')
        category = request.GET.get('category', '')
        
        # Superusuario ve todas las conexiones
        if request.user.is_superuser:
            connections = Connection.objects.all()
        else:
            # Usuario staff ve solo las conexiones con permiso ETL
            user_roles = auth_backend.get_roles(request.user)
            all_user_roles = list(user_roles) + [request.user.username]
            # Obtener IDs de conexiones donde el rol tiene permiso ETL
            role_connection_ids = ConnectionRole.objects.filter(
                role__in=all_user_roles,
                can_use_etl=True
            ).values_list('connection_id', flat=True)
            connections = Connection.objects.filter(
                Q(allow_all_etl=True) |
                Q(created_by=request.user.username) |
                Q(id__in=role_connection_ids)
            ).distinct()
        
        # Filtrar por tipo si se especifica
        if conn_type:
            connections = connections.filter(type=conn_type)
        
        # Filtrar por categoría
        if category == 'database':
            connections = connections.filter(type__in=['PostGIS', 'Oracle', 'SQLServer', 'MySQL'])
        elif category == 'api':
            connections = connections.filter(type__in=['indenova', 'segex', 'sharepoint', 'padron-atm', 'sgarexws', 'gestiona'])
        
        result = []
        for conn in connections.order_by('name'):
            result.append({
                'id': conn.id,
                'name': conn.name,
                'type': conn.type,
                'category': conn.get_type_category(),
            })
        
        return JsonResponse({'success': True, 'connections': result})
    
    except Exception as e:
        logger.exception("Error getting ETL connections")
        return JsonResponse({'success': False, 'error': str(e)})


@login_required()
@require_GET
@staff_required
def connection_params_for_etl(request, connection_id):
    """
    Endpoint para obtener los parámetros de conexión para uso en ETL.
    Verifica permisos ETL antes de devolver los datos.
    """
    try:
        connection = Connection.objects.get(id=connection_id)
        
        # Verificar permisos ETL
        if not request.user.is_superuser:
            user_roles = auth_backend.get_roles(request.user)
            all_user_roles = list(user_roles) + [request.user.username]
            has_access = (
                connection.allow_all_etl or
                connection.created_by == request.user.username or
                connection.roles.filter(role__in=all_user_roles, can_use_etl=True).exists()
            )
            if not has_access:
                return JsonResponse({'success': False, 'error': _('Access denied')})
        
        params = connection.get_connection_params()
        
        return JsonResponse({
            'success': True,
            'id': connection.id,
            'name': connection.name,
            'type': connection.type,
            'connection_params': params
        })
    
    except Connection.DoesNotExist:
        return JsonResponse({'success': False, 'error': _('Connection not found')})
    except Exception as e:
        logger.exception(f"Error getting connection params for ETL: {connection_id}")
        return JsonResponse({'success': False, 'error': str(e)})


def _wms_getcapabilities_url(raw_url):
    """Asegura que la URL pide GetCapabilities, sin pisar un REQUEST ya indicado."""
    raw_url = (raw_url or '').strip()
    parts = urllib.parse.urlparse(raw_url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    keys = {key.lower() for key, _value in query}
    if 'request' not in keys:
        if 'service' not in keys:
            query.append(('SERVICE', 'WMS'))
        query.append(('REQUEST', 'GetCapabilities'))
    return urllib.parse.urlunparse(parts._replace(query=urllib.parse.urlencode(query)))


def _wms_capabilities_document(payload):
    sample = payload[:8192].lower() if payload else b''
    return b'wms_capabilities' in sample or b'wmt_ms_capabilities' in sample


def _test_wms_connection(connection_params):
    """
    Comprueba que la URL responde con un documento GetCapabilities.
    Un GET a la URL tal cual no basta: muchos servidores devuelven 200 con
    una página de error, y un código distinto de 2xx también tiene que fallar.
    """
    try:
        url = _wms_getcapabilities_url(connection_params.get('url'))
        if not urllib.parse.urlparse(url).scheme or not urllib.parse.urlparse(url).netloc:
            return {
                'error': _('Connection failed') + '<br>' + _('The URL did not return a WMS GetCapabilities document.'),
                'success': False
            }
        username = (connection_params.get('username') or '').strip()
        password = connection_params.get('password') or ''
        auth = (username, password) if username else None
        try:
            response = url_safety.safe_get(url, auth=auth, timeout=20, verify=False, stream=True)
        except url_safety.UnsafeUrlError as e:
            return {
                'error': _('Connection failed') + '<br>' + str(e),
                'success': False
            }
        try:
            status_code = response.status_code
            chunk = next(response.iter_content(8192), b'')
            if isinstance(chunk, str):
                chunk = chunk.encode('utf-8', 'replace')
        finally:
            response.close()
        if status_code < 200 or status_code >= 300:
            return {
                'error': _('Connection failed') + '<br>' + _("Status code: ") + str(status_code),
                'success': False
            }
        if not _wms_capabilities_document(chunk):
            return {
                'error': _('Connection failed') + '<br>' + _('The URL did not return a WMS GetCapabilities document.'),
                'success': False
            }
        return {'success': True}
    except Exception as e:
        logger.exception("Error connecting WMS")
        return {
            'error': _('Connection failed') + '<br>' + escape(strip_tags(str(e))),
            'success': False
        }


@login_required()
@staff_required
def test_connection(request):
    if request.method == 'POST':
        datastore_type = request.POST.get('ds_type')
        connection_params = json.loads(request.POST.get('connection_params'))
        if datastore_type == 'v_PostGIS':

            try:
                connection = psycopg2.connect(
                    user = connection_params.get('user'),
                    password = connection_params.get('passwd'),
                    host = connection_params.get('host'),
                    port = connection_params.get('port'),
                    database = connection_params.get('database')
                )
                response = { 'success': True }
                connection.close()

            except Exception as e:
                response = {
                    'error': str(e),
                    'success': False
                }
        elif datastore_type == 'e_WMS':
            response = _test_wms_connection(connection_params)
        else:
                response = {
                    'error': _('Connection error'),
                    'success': False
                }
        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')

#@login_required(login_url='/gvsigonline/auth/login_user/')
@csrf_exempt
@public_api_throttle()
def register_action(request):
    if request.method == 'POST':
        layer_name = request.POST.get('layer_name')
        workspace = request.POST.get('workspace')
        try:
            if workspace:
                layer = Layer.objects.get(name=layer_name, datastore__workspace__name=workspace)
            else:
                layer = Layer.objects.get(name=layer_name, external=True)

            if request.user.is_anonymous:
                record_event(layer, VERB_LAYER, action_object=layer, channel=CHANNEL_CLASSIC)
            else:
                record_event(request.user, VERB_LAYER, action_object=layer, channel=CHANNEL_CLASSIC)
        except:
            logger.exception(f"register action - layer: {layer_name} - ws: {workspace}")
        return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')


@login_required()
@staff_required
def field_trigger_info(request):
    """
    Obtiene información sobre los triggers asociados a un campo.
    """
    field_name = request.GET.get('field')
    layer_id = request.GET.get('layer_id')
    
    if not field_name or not layer_id:
        return JsonResponse({'error': _('Missing required parameters')}, status=400)
    
    try:
        layer = Layer.objects.get(id=int(layer_id))
    except Layer.DoesNotExist:
        return JsonResponse({'error': _('Layer not found')}, status=404)
    
    triggers = []
    
    # Buscar triggers tradicionales (Trigger model)
    for trigger in Trigger.objects.filter(layer=layer, field=field_name):
        triggers.append({
            'type': 'procedure',
            'name': str(trigger.procedure.localized_label),
            'id': trigger.id
        })
    
    # Buscar ConnectionTrigger asociados al campo
    for lct in LayerConnectionTrigger.objects.filter(layer=layer, field_name=field_name):
        triggers.append({
            'type': 'connection_trigger',
            'name': lct.trigger.name,
            'id': lct.id,
            'is_calculated_field': lct.trigger.is_calculated_field
        })
    
    return JsonResponse({
        'has_triggers': len(triggers) > 0,
        'triggers': triggers
    })


@login_required()
@staff_required
def db_field_delete(request):
    if request.method == 'POST':
        try:
            field = request.POST.get('field')
            #layer_name = request.POST['layer_name']
            layer_id = request.POST.get('layer_id')
            layer = Layer.objects.get(id=layer_id)
            if not utils.can_manage_layer(request, layer):
                return HttpResponseForbidden('{"response": "Not authorized"}', content_type='application/json')
            if (layer.datastore.type != 'v_PostGIS'):
                return utils.get_exception(400, 'Error in the input params')
            for ctrl_field in settings.CONTROL_FIELDS:
                if field == ctrl_field.get('name'):
                    return utils.get_exception(400, _('Control field "{0}" cannot be deleted').format(field))
            params = json.loads(layer.datastore.connection_params)
            con = Introspect(database=params['database'], host=params['host'], port=params['port'], user=params['user'], password=params['passwd'])
            schema = params.get('schema', 'public')
            field_conf, field_enum = layer_history.layer_field_meta(layer, field)
            con.delete_column(schema, layer.source_name, field, username=request.user.username,
                              history_label=_('Delete field: {0}').format(field),
                              field_conf=field_conf, enumeration=field_enum)
            con.close()

            layer_conf = ast.literal_eval(layer.conf) if layer.conf else {}
            for f in layer_conf.get('fields', []):
                if f['name'] == field:
                    layer_conf.get('fields').remove(f)
            layer.conf = layer_conf
            layer.save()
            LayerFieldEnumeration.objects.filter(layer=layer, field=field).delete()
            triggers = Trigger.objects.filter(layer=layer, field=field)
            for trigger in triggers:
                trigger.drop()
            triggers.delete()
            
            # Eliminar también los ConnectionTrigger asociados al campo
            layer_conn_triggers = LayerConnectionTrigger.objects.filter(layer=layer, field_name=field)
            for lct in layer_conn_triggers:
                try:
                    lct.uninstall()
                except Exception as e:
                    logger.warning(f"Error uninstalling trigger {lct.trigger.name}: {e}")
            layer_conn_triggers.delete()


            layer_history.log_layer_columns(layer)
            gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
            gs.reload_featuretype(layer, nativeBoundingBox=False, latLonBoundingBox=False)
            gs.reload_nodes()
            return HttpResponse('{"response": "ok"}', content_type='application/json')
        except psycopg2.ProgrammingError as e:
            logger.exception(_('Error renaming field. Cause: {0}').format(str(e)))
            if e.pgcode == '42703':
                return utils.get_exception(400, _('Field does not exist. Probably, it was deleted or renamed concurrently by another user'))
        except Exception as e:
            logger.exception(_('Error deleting field. Cause: {0}').format(str(e)))
    return utils.get_exception(400, 'Error in the input params')

"""
@login_required()
@staff_required
def db_field_changetype(request):
    pass
"""

@login_required()
@staff_required
def db_field_rename(request):
    if request.method == 'POST':
        try:
            field = request.POST.get('field')
            new_field_name = request.POST.get('new_field_name').lower()
            if _valid_sql_name_regex.search(new_field_name) == None:
                return utils.get_exception(400, 'Invalid field name: {fname}. Fields must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers'.format(fname=new_field_name))
            layer_id = request.POST.get('layer_id')
            layer = Layer.objects.get(id=layer_id)
            if not utils.can_manage_layer(request, layer):
                return HttpResponseForbidden('{"response": "Not authorized"}', content_type='application/json')
            if not (layer.datastore.type == 'v_PostGIS'):
                return utils.get_exception(400, 'Error in the input params')
            for ctrl_field in settings.CONTROL_FIELDS:
                if field == ctrl_field.get('name'):
                    return utils.get_exception(400, _('Control field "{0}" cannot be renamed').format(field))
                elif new_field_name == ctrl_field.get('name'):
                    return utils.get_exception(400, _('The field name "{0}" is a reserved name').format(field))
            params = json.loads(layer.datastore.connection_params)
            con = Introspect(database=params['database'], host=params['host'], port=params['port'], user=params['user'], password=params['passwd'])
            schema = params.get('schema', 'public')
            con.rename_column(schema, layer.source_name, field, new_field_name)
            con.close()

            layer_conf = ast.literal_eval(layer.conf) if layer.conf else {}
            for f in layer_conf.get('fields', []):
                if f['name'] == field:
                    f['name'] = new_field_name
            layer.conf = layer_conf
            layer.save()

            for enumDef in LayerFieldEnumeration.objects.filter(layer=layer, field=field):
                enumDef.field = new_field_name
                enumDef.save()

            for triggerDef in Trigger.objects.filter(layer=layer, field=field):
                triggerDef.drop()
                triggerDef.field = new_field_name
                triggerDef.save()
                triggerDef.install()

            layer_history.log_layer_columns(layer)
            gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
            gs.reload_featuretype(layer, nativeBoundingBox=False, latLonBoundingBox=False)
            gs.reload_nodes()
            return HttpResponse('{"response": "ok"}', content_type='application/json')
        except psycopg2.ProgrammingError as e:
            logger.exception(_('Error renaming field. Cause: {0}').format(str(e)))
            if e.pgcode == '42703':
                return utils.get_exception(400, _('Field does not exist. Probably, it was deleted or renamed concurrently by another user'))
        except rest_geoserver.RequestError as e:
            logger.exception(_('Error renaming field. Cause: {0}').format(e.get_detailed_message()))
        except Exception as e:
            logger.exception(_('Error renaming field. Cause: {0}').format(str(e)))
    return utils.get_exception(400, 'Error in the input params')

@login_required()
@staff_required
def db_save_field_format(request):
    if request.method == 'POST':
        try:
            field_name = request.POST.get('field')
            layer_id = request.POST.get('layer_id')
            symbol = request.POST.get('symbol', '')
            symbol_position = request.POST.get('symbol_position', 'after')
            decimal_places = request.POST.get('decimal_places', '2')
            thousands_separator = request.POST.get('thousands_separator', '')
            decimal_separator = request.POST.get('decimal_separator', ',')
            
            layer = Layer.objects.get(id=layer_id)
            
            if not utils.can_manage_layer(request, layer):
                return HttpResponseForbidden('{"response": "Not authorized"}', content_type='application/json')
            
            field_format = {
                'symbol': symbol,
                'symbol_position': symbol_position,
                'decimal_places': int(decimal_places),
                'thousands_separator': thousands_separator,
                'decimal_separator': decimal_separator
            }
            
            try:
                if layer.conf:
                    if isinstance(layer.conf, dict):
                        current_conf = layer.conf
                    elif isinstance(layer.conf, str):
                        try:
                            current_conf = ast.literal_eval(layer.conf)
                        except (ValueError, SyntaxError):
                            try:
                                current_conf = json.loads(layer.conf)
                            except json.JSONDecodeError:
                                logger.warning(f"Could not parse layer.conf for field {field_name}: {layer.conf}")
                                current_conf = {}
                    else:
                        current_conf = {}
                else:
                    current_conf = {}
                
                fields = current_conf.get('fields', [])
                field_updated = False
                
                for i, field in enumerate(fields):
                    if field.get('name') == field_name:
                        field['field_format'] = field_format
                        fields[i] = field
                        field_updated = True
                        break
                
                if not field_updated:
                    new_field = {
                        'name': field_name,
                        'field_format': field_format
                    }
                    fields.append(new_field)
                
                current_conf['fields'] = fields
                
                try:
                    layer.conf = current_conf
                except:
                    try:
                        layer.conf = json.dumps(current_conf)
                    except TypeError:
                        def convert_for_json(obj):
                            if isinstance(obj, bool):
                                return obj
                            elif isinstance(obj, dict):
                                return {k: convert_for_json(v) for k, v in obj.items()}
                            elif isinstance(obj, list):
                                return [convert_for_json(item) for item in obj]
                            else:
                                return obj
                        
                        converted_conf = convert_for_json(current_conf)
                        layer.conf = json.dumps(converted_conf)
                
                layer.save()
                return HttpResponse('{"response": "ok"}', content_type='application/json')
                
            except Exception as e:
                logger.warning(f"Error saving field_format for field {field_name}: {str(e)}")
                return utils.get_exception(400, f'Error saving field format: {str(e)}')
                
        except Exception as e:
            logger.exception(_('Error saving field format. Cause: {0}').format(str(e)))
            return utils.get_exception(400, f'Error saving field format: {str(e)}')
    
    return utils.get_exception(400, 'Error in the input params')

@login_required()
@staff_required
def db_delete_field_format(request):
    if request.method == 'POST':
        try:
            field_name = request.POST.get('field')
            layer_id = request.POST.get('layer_id')
            
            layer = Layer.objects.get(id=layer_id)
            
            if not utils.can_manage_layer(request, layer):
                return HttpResponseForbidden('{"response": "Not authorized"}', content_type='application/json')
            
            try:
                if layer.conf:
                    if isinstance(layer.conf, dict):
                        current_conf = layer.conf
                    elif isinstance(layer.conf, str):
                        try:
                            current_conf = ast.literal_eval(layer.conf)
                        except (ValueError, SyntaxError):
                            try:
                                current_conf = json.loads(layer.conf)
                            except json.JSONDecodeError:
                                logger.warning(f"Could not parse layer.conf for field {field_name}: {layer.conf}")
                                current_conf = {}
                    else:
                        current_conf = {}
                else:
                    current_conf = {}
                
                fields = current_conf.get('fields', [])
                field_updated = False
                
                for i, field in enumerate(fields):
                    if field.get('name') == field_name:
                        field['field_format'] = {}
                        field_updated = True
                        break
                
                # Solo actualizar si se encontró y modificó el campo
                if field_updated:
                    current_conf['fields'] = fields
                    
                    try:
                        layer.conf = current_conf
                    except:
                        try:
                            layer.conf = json.dumps(current_conf)
                        except TypeError:
                            def convert_for_json(obj):
                                if isinstance(obj, bool):
                                    return obj
                                elif isinstance(obj, dict):
                                    return {k: convert_for_json(v) for k, v in obj.items()}
                                elif isinstance(obj, list):
                                    return [convert_for_json(item) for item in obj]
                                else:
                                    return obj
                            
                            converted_conf = convert_for_json(current_conf)
                            layer.conf = json.dumps(converted_conf)
                    
                    layer.save()
                    return HttpResponse('{"response": "ok"}', content_type='application/json')
                else:
                    return HttpResponse('{"response": "ok"}', content_type='application/json')
                    
            except Exception as e:
                logger.warning(f"Error deleting field_format for field {field_name}: {str(e)}")
                return utils.get_exception(400, f'Error deleting field format: {str(e)}')
                
        except Exception as e:
            logger.exception(_('Error deleting field format. Cause: {0}').format(str(e)))
            return utils.get_exception(400, f'Error deleting field format: {str(e)}')
    
    return utils.get_exception(400, 'Error in the input params')

@login_required()
@staff_required
def get_field_format(request):
    if request.method == 'GET':
        try:
            field_name = request.GET.get('field')
            layer_id = request.GET.get('layer_id')
            
            layer = Layer.objects.get(id=layer_id)
            
            if not utils.can_manage_layer(request, layer):
                return HttpResponseForbidden('{"response": "Not authorized"}', content_type='application/json')
            
            try:
                if layer.conf:
                    if isinstance(layer.conf, dict):
                        current_conf = layer.conf
                    elif isinstance(layer.conf, str):
                        try:
                            current_conf = ast.literal_eval(layer.conf)
                        except (ValueError, SyntaxError):
                            try:
                                current_conf = json.loads(layer.conf)
                            except json.JSONDecodeError:
                                logger.warning(f"Could not parse layer.conf for field {field_name}: {layer.conf}")
                                current_conf = {}
                    else:
                        current_conf = {}
                else:
                    current_conf = {}
                
                fields = current_conf.get('fields', [])
                field_format = {}
                
                for field in fields:
                    if field.get('name') == field_name:
                        field_format = field.get('field_format', {})
                        break
                
                response_data = {
                    'status': 'success',
                    'field_format': field_format,
                    'has_format': bool(field_format)
                }
                
                return HttpResponse(json.dumps(response_data), content_type='application/json')
                    
            except Exception as e:
                logger.warning(f"Error getting field_format for field {field_name}: {str(e)}")
                return utils.get_exception(400, f'Error getting field format: {str(e)}')
                
        except Exception as e:
            logger.exception(_('Error getting field format. Cause: {0}').format(str(e)))
            return utils.get_exception(400, f'Error getting field format: {str(e)}')
    
    return utils.get_exception(400, 'Error in the input params')

@login_required()
@staff_required
def db_add_field(request):
    if request.method == 'POST':
        layer = None
        try:
            field_name = request.POST.get('field').lower()
            if _valid_sql_name_regex.search(field_name) == None:
                return utils.get_exception(400, 'Invalid field name: {fname}. Fields must begin with a letter or an underscore (_). Subsequent characters can be letters, underscores or numbers'.format(fname=field_name))
            field_type = request.POST.get('type')
            layer_id = request.POST.get('layer_id')
            enumkey = request.POST.get('enumkey')
            calculation = request.POST.get('calculation')
            gvsigol_type = request.POST.get('gvsigol_type', '')
            type_params = request.POST.get('type_params', '{}')
            field_format = request.POST.get('field_format', '{}')
            layer = Layer.objects.get(id=layer_id)

            conflict = utils.get_field_calculation_conflict(field_type, calculation)
            if conflict:
                return utils.get_exception(400, conflict)

            for ctrl_field in settings.CONTROL_FIELDS:
                if field_name == ctrl_field.get('name'):
                    return utils.get_exception(400, _('The field name "{0}" is a reserved name').format(field_name))

            if not utils.can_manage_layer(request, layer):
                return HttpResponseForbidden('{"response": "Not authorized"}', content_type='application/json')
            if not (layer.datastore.type == 'v_PostGIS'):
                return utils.get_exception(400, 'Error in the input params')
            params = json.loads(layer.datastore.connection_params)
            schema = params.get('schema', 'public')
            gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
            iconn = Introspect(database=params['database'], host=params['host'], port=params['port'], user=params['user'], password=params['passwd'])
            with iconn as con:
                sql_type = gs.gvsigol_to_sql_type(field_type)
                if not sql_type:
                    return utils.get_exception(400, _('Field type not supported'))
                try:
                    con.add_column(schema, layer.source_name, field_name, sql_type)
                except psycopg2.ProgrammingError as e:
                    logger.exception("Error adding field")
                    return utils.get_exception(400, _('Error adding field. Probably the field "{0}" already exists. Database message: {1}').format(field_name, str(e)))

            if enumkey:
                field_enum = LayerFieldEnumeration()
                field_enum.layer = layer
                field_enum.field = field_name
                field_enum.enumeration_id = int(enumkey)
                field_enum.multiple = True if field_type == 'multiple_enumeration' else False
                field_enum.save()
            if calculation:
                try:
                    procedure = TriggerProcedure.objects.get(signature=calculation)
                    trigger = Trigger()
                    trigger.layer = layer
                    trigger.field = field_name
                    trigger.procedure = procedure
                    trigger.save()

                    trigger.install()
                except Exception:
                    logger.exception("Error creating trigger for calculated field")
                    raise

            layer_history.log_layer_columns(layer)
            expose_pks = gs.datastore_check_exposed_pks(layer.datastore)
            gs.reload_featuretype(layer, nativeBoundingBox=False, latLonBoundingBox=False)
            gs.reload_nodes()
            layer.get_config_manager().refresh_field_conf(include_pks=expose_pks)
            
            # Guardar gvsigol_type y type_params en la configuración del campo
            try:
                if layer.conf:
                    if isinstance(layer.conf, dict):
                        current_conf = layer.conf
                    elif isinstance(layer.conf, str):
                        try:
                            current_conf = ast.literal_eval(layer.conf)
                        except (ValueError, SyntaxError):
                            try:
                                current_conf = json.loads(layer.conf)
                            except json.JSONDecodeError:
                                logger.warning(f"Could not parse layer.conf for field {field_name}: {layer.conf}")
                                current_conf = {}
                    else:
                        current_conf = {}
                else:
                    current_conf = {}
                
                fields = current_conf.get('fields', [])
                field_updated = False
                
                for i, field in enumerate(fields):
                    if field.get('name') == field_name:
                        field['gvsigol_type'] = gvsigol_type
                        
                        if type_params != '{}':
                            try:
                                type_params_dict = json.loads(type_params)
                                field['type_params'] = type_params_dict
                            except json.JSONDecodeError:
                                logger.warning(f"Invalid JSON in type_params for field {field_name}: {type_params}")
                                field['type_params'] = {}
                        else:
                            field['type_params'] = {}                        

                        # Guardar field_format
                        if field_format != '{}':
                            try:
                                field_format_dict = json.loads(field_format)
                                field['field_format'] = field_format_dict
                            except json.JSONDecodeError:
                                logger.warning(f"Invalid JSON in field_format for field {field_name}: {field_format}")
                                field['field_format'] = {}
                        else:
                            field['field_format'] = {}

                        if gvsigol_type == 'link':
                            field['editable'] = False
                            field['editableactive'] = False
                        
                        fields[i] = field
                        field_updated = True
                        break
                
                # Si no se encontró el campo, añadirlo
                if not field_updated:
                    new_field = {
                        'name': field_name,
                        'gvsigol_type': gvsigol_type,
                        'type_params': {},
                        'field_format': {}
                    }
                    
                    if type_params != '{}':
                        try:
                            type_params_dict = json.loads(type_params)
                            new_field['type_params'] = type_params_dict
                        except json.JSONDecodeError:
                            logger.warning(f"Invalid JSON in type_params for field {field_name}: {type_params}")
                    
                    # Guardar field_format
                    if field_format != '{}':
                        try:
                            field_format_dict = json.loads(field_format)
                            new_field['field_format'] = field_format_dict
                        except json.JSONDecodeError:
                            logger.warning(f"Invalid JSON in field_format for field {field_name}: {field_format}")
                    
                    if gvsigol_type == 'link':
                        new_field['editable'] = False
                        new_field['editableactive'] = False
                    
                    fields.append(new_field)
                
                # Actualizar solo la sección de campos en la configuración
                current_conf['fields'] = fields
                
                try:
                    layer.conf = current_conf
                except:
                    try:
                        layer.conf = json.dumps(current_conf)
                    except TypeError:
                        def convert_for_json(obj):
                            if isinstance(obj, bool):
                                return obj
                            elif isinstance(obj, dict):
                                return {k: convert_for_json(v) for k, v in obj.items()}
                            elif isinstance(obj, list):
                                return [convert_for_json(item) for item in obj]
                            else:
                                return obj
                        
                        converted_conf = convert_for_json(current_conf)
                        layer.conf = json.dumps(converted_conf)
                
                layer.save()

                
            except Exception as e:
                logger.warning(f"Error saving gvsigol_type/type_params for field {field_name}: {str(e)}")
            
            layer.save()
            return HttpResponse('{"response": "ok"}', content_type='application/json')
        except Exception as e:
            logger.exception(_('Error creating field. Cause: {0}').format(str(e)))

            # clean potential half created field
            try:
                if layer:
                    LayerFieldEnumeration.objects.filter(layer=layer, field=field_name).delete()
                    for trigger_def in Trigger.objects.filter(layer=layer, field=field_name):
                        try:
                            trigger_def.drop()
                        except Exception:
                            logger.exception("Error dropping trigger while rolling back field creation")
                        trigger_def.delete()
                    if 'params' in locals() and params:
                        iconn = Introspect(database=params['database'], host=params['host'], port=params['port'], user=params['user'], password=params['passwd'])
                        with iconn as con:
                            schema = params.get('schema', 'public')
                            con.delete_column(schema, layer.source_name, field_name)
            except Exception:
                logger.exception("Error rolling back field creation")
            return utils.get_exception(400, _('Error creating field. Cause: {0}').format(str(e)))

    return utils.get_exception(400, 'Error in the input params')

@login_required()
@require_safe
@staff_required
def sqlview_list(request):
    if request.user.is_superuser:
        sql_views = SqlView.objects.all().order_by('name')
    else:
        sql_views = SqlView.objects.filter(created_by=request.user.username).order_by('name')
    response = {
        'sqlviews': sql_views
    }
    return render(request, 'sqlview_list.html', response)

@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def sqlview_update(request, view_id):
    sql_view = SqlView.objects.get(pk=view_id)
    return _sqlview_update(request, True, sql_view)

@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@staff_required
def sqlview_add(request):
    return _sqlview_update(request, False)

def _check_join_field_types(from_def):
    table_aliases = {}
    for idx, from_table in enumerate(from_def):
        alias = from_table.get('alias', from_table.get('name'))
        table_aliases[alias] = from_table
        if idx > 0:
            join_field1 = from_table.get('join_field1')
            table_alias = join_field1.get('table_alias')
            t = table_aliases.get(table_alias)
            ds = Datastore.objects.get(pk=t.get('datastore_id'))
            i, params = ds.get_db_connection()
            join_field1_type = None
            join_field2_type = None
            with i as c:
                info = c.get_fields_info(t.get('name'), schema=t.get('schema'))
            for field in info:
                if field.get('name') == join_field1.get('name'):
                    join_field1_type = field.get('type')
            join_field2 = from_table.get('join_field2')
            table_alias = join_field2.get('table_alias')
            t = table_aliases.get(table_alias)
            ds = Datastore.objects.get(pk=t.get('datastore_id'))
            i, params = ds.get_db_connection()
            with i as c:
                info = c.get_fields_info(t.get('name'), schema=t.get('schema'))
            for field in info:
                if field.get('name') == join_field2.get('name'):
                    join_field2_type = field.get('type')
            if join_field1_type != join_field2_type:
                return gettext("Join fields must have the same type: {field1}({type1}) - {field2}({type2})".format(field1=join_field1.get('name'), type1=join_field1_type, field2=join_field2.get('name'), type2=join_field2_type))
    return ""


def _drop_renamed_sqlview(previous):
    """Tras renombrar una vista SQL (o moverla de almacén), borra la vista con el nombre anterior
    si ninguna capa la usa. Si alguna la usa, se conserva para no romperla."""
    try:
        old_ds = Datastore.objects.get(pk=previous['datastore_id'])
        if Layer.objects.filter(datastore=old_ds, source_name=previous['name']).exists() or \
                Layer.objects.filter(datastore=old_ds, name=previous['name']).exists():
            logger.warning("SQL view %s renamed: the old view is kept because a layer uses it", previous['name'])
            return
        old_schema = json.loads(old_ds.connection_params or '{}').get('schema', 'public')
        i, params = old_ds.get_db_connection()
        with i as c:
            c.delete_view(old_schema, previous['name'])
            c.delete_geoserver_view_pk_columns(old_schema, previous['name'])
    except Exception:
        logger.exception("error dropping renamed SQL view %s", previous.get('name'))


def _sqlview_update(request, is_update, sql_view=None):
    view_id = ''
    if request.method == 'POST':
        if sql_view is None:
            sql_view = SqlView()
            sql_view.created_by = request.user.username
            form = SqlViewForm(request.user, request.POST)
        else:
            if not request.user.is_superuser and sql_view.created_by != request.user.username:
                return forbidden_view(request)
            # Lo guardado antes de cambiar nada: el formulario modifica la instancia al validar y,
            # si la vista nueva no se puede crear, se vuelve a esto
            previous = {'name': sql_view.name, 'datastore_id': sql_view.datastore_id,
                        'json_def': copy.deepcopy(sql_view.json_def)}
            form = SqlViewForm(request.user, request.POST, instance=sql_view)
            view_id = sql_view.id
        if form.is_valid():
            try:
                sql_view.name = form.cleaned_data.get('name')
                sql_view.datastore = form.cleaned_data.get('datastore')
                target_datastore_params = json.loads(sql_view.datastore.connection_params)
                target_schema = target_datastore_params.get('schema', 'public')
                from_objs = []
                table_fields = {}
                table_geoms = {}
                table_pks = {}
                field_aliases = {}
                pks = []
                main_table = None
                from_def = []
                for idx, table in enumerate(form.cleaned_data.get('from_tables')):
                    table_alias = table.get('alias')
                    table_name = table.get('name')
                    field_aliases[table_alias] = {}
                    ds = Datastore.objects.get(pk=int(table.get('datastore_id')))
                    if not utils.can_use_datastore(request.user, ds):
                        return HttpResponseForbidden("The user can't use this datastore: {}".format(table.get('datastore_id')))
                    i, params = ds.get_db_connection()
                    schema = params.get('schema', 'public')
                    with i as c:
                        table_pks[table_alias] = c.get_pk_columns(table_name, schema=schema) or []
                        if idx == 0:
                            pks = table_pks[table_alias]
                            main_table = table_alias
                        table_fields[table_alias] = c.get_fields(table_name, schema=schema)
                        table_geoms[table_alias] = set(c.get_geometry_columns(table_name, schema=schema) or [])

                    if idx > 0:
                        join_field1 = table.get('join_field1')
                        join_field2 = table.get('join_field2')
                        join_fields = [
                            SqlJoinFields(
                                SqlField(join_field1.get('table_alias'), join_field1.get('name')),
                                SqlField(join_field2.get('table_alias'), join_field2.get('name'))
                            )
                        ]
                    else:
                        join_fields = None

                    ft_obj = SqlFrom(schema, table_name, table_alias, join_fields=join_fields)
                    ft_json = ft_obj.to_json()
                    ft_json['datastore_id'] = ds.id
                    ft_json['datastore_name'] = str(ds)
                    from_def.append(ft_json)
                    from_objs.append(ft_obj)

                field_objs = []
                for idx, field in enumerate(form.cleaned_data.get('fields')):
                    if field.get('generated'):
                        continue
                    table_alias = field.get('table_alias')
                    field_name = field.get('name')
                    field_alias = field.get('alias')
                    if not field_name in table_fields[table_alias]:
                        form.add_error(None, gettext_lazy('Field does not exist: {field}').format(field_name))
                        raise Exception

                    field_obj = SqlField(table_alias, field_name, field_alias)

                    field_objs.append(field_obj)
                    field_aliases[table_alias][field_name] = field_alias
                where_def = form.cleaned_data.get('where_clause') or {}

                def _validate_where_items(items):
                    for cond in items:
                        if cond.get('type') == 'group' or ('conditions' in cond and not cond.get('table_alias')):
                            _validate_where_items(cond.get('conditions') or [])
                            continue
                        table_alias = cond.get('table_alias')
                        field_name = cond.get('name')
                        if table_alias not in table_fields:
                            form.add_error(None, gettext_lazy('Filter references unknown table alias: {alias}').format(alias=table_alias))
                            raise Exception
                        if field_name not in table_fields[table_alias]:
                            form.add_error(None, gettext_lazy('Filter field does not exist: {field}').format(field=field_name))
                            raise Exception

                _validate_where_items(where_def.get('conditions') or [])
                geometry_keys = set()
                for table_alias, geoms in table_geoms.items():
                    for geom_name in geoms:
                        geometry_keys.add((table_alias, geom_name))
                geometry_choice = form.cleaned_data.get('geometry') or {}
                pk_choice = form.cleaned_data.get('pk_clause') or {}
                if not pk_choice.get('mode'):
                    if len(from_objs) > 1:
                        pk_choice = {'mode': 'generated'}
                    elif pks:
                        pk_choice = {'mode': 'field', 'table_alias': main_table, 'name': pks[0]}
                if pk_choice.get('mode') == 'field':
                    t_alias = pk_choice.get('table_alias')
                    f_name = pk_choice.get('name')
                    if t_alias not in table_fields or f_name not in table_fields.get(t_alias, []):
                        form.add_error(None, gettext_lazy('The selected primary key does not exist: {field}').format(field=f_name))
                        raise Exception
                try:
                    field_objs, pk_aliases, geometry_json, pk_json = prepare_sqlview_select_fields(
                        field_objs, main_table, pks, geometry_keys,
                        geometry_choice=geometry_choice or None,
                        pk_choice=pk_choice,
                        table_pks=table_pks,
                    )
                except SqlViewFieldError as e:
                    if e.code == 'missing_pk':
                        form.add_error(None, gettext_lazy('A primary key is required for the view'))
                    elif e.code == 'multiple_geometry':
                        form.add_error(None, gettext_lazy('Multiple geometry columns were selected. Choose a single geometry for the view.'))
                    elif e.code == 'unknown_geometry':
                        form.add_error(None, gettext_lazy('The selected geometry column does not exist: {field}').format(field=e.params.get('field')))
                    else:
                        form.add_error(None, str(e))
                    raise Exception
                field_defs = [ f.to_json() for f in field_objs]
                sql_view.json_def = {
                    'fields': field_defs,
                    'from': from_def,
                    'pks': pk_aliases,
                }
                if pk_json:
                    sql_view.json_def['pk'] = pk_json
                if geometry_json:
                    sql_view.json_def['geometry'] = geometry_json
                if where_def.get('conditions'):
                    sql_view.json_def['where'] = where_def
                sql_view.save()
                view_id = sql_view.id
                # re-set the form in case there are some error after this point
                form.cleaned_data['from_tables'] = json.dumps(sql_view.json_def['from'])
                form.cleaned_data['fields'] = json.dumps(sql_view.json_def['fields'])
                form.cleaned_data['where_clause'] = json.dumps(sql_view.json_def.get('where', {}))
                form.cleaned_data['geometry'] = json.dumps(sql_view.json_def.get('geometry', {}))
                form.cleaned_data['pk_clause'] = json.dumps(sql_view.json_def.get('pk', {}))
                # Misma vista (ni nombre ni almacén cambian): se sustituye. Si cambian, el nombre nuevo
                # tiene que estar libre, como al crearla (antes se borraba lo que hubiera con ese nombre)
                same_object = is_update and previous['name'] == sql_view.name \
                    and previous['datastore_id'] == sql_view.datastore_id
                try:
                    i, params = sql_view.datastore.get_db_connection()
                    with i as c:
                        previous_sql = None
                        if c.object_exists(target_schema, sql_view.name):
                            if same_object:
                                previous_sql = c.get_view_definition(target_schema, sql_view.name)
                                c.delete_view(target_schema, sql_view.name)
                            else:
                                form.add_error(None, gettext_lazy('An object already exists with name: {}').format(sql_view.name))
                                raise Exception
                        if not c.create_view(target_schema, sql_view.name, from_objs, field_objs, where=where_def or None):
                            if previous_sql:
                                # La vista anterior se borró para crear la nueva: se restaura
                                try:
                                    c.create_view_from_sql(target_schema, sql_view.name, previous_sql)
                                except Exception:
                                    logger.exception("error restoring previous SQL view %s", sql_view.name)
                            msg = _check_join_field_types(from_def)
                            if msg:
                                form.add_error(None, msg)
                            elif getattr(c, 'last_error', None):
                                form.add_error(None, gettext_lazy('The view could not be created: {error}').format(error=c.last_error))
                            else:
                                form.add_error(None, gettext_lazy('The view could not be created'))
                            raise Exception
                        if same_object: # delete and insert again in case the pk field has a new alias
                            c.delete_geoserver_view_pk_columns(target_schema, sql_view.name)
                        if not c.insert_geoserver_view_pk_columns(target_schema, sql_view.name, pk_aliases):
                            form.add_error(None, gettext_lazy('Pk columns could not be inserted'))
                            raise Exception
                    if is_update and not same_object:
                        _drop_renamed_sqlview(previous)
                        # TODO: we should add indexes to the join fields to ensure optimal performance
                        # TODO: maybe we should warn the user if a view name is changed and some layer relies in the old name
                        # TODO: maybe we should warn the user if a view is deleted and some layer relies in the old name
                    return redirect('sqlview_list')
                except Exception as e:
                    logger.exception("error")
                    if len(form.errors) == 0:
                        form.add_error(None, str(e))
                    if not is_update:
                        i, params = sql_view.datastore.get_db_connection()
                        with i as c:
                            c.delete_view(target_schema, sql_view.name)
                            c.delete_geoserver_view_pk_columns(target_schema, sql_view.name)
                        sql_view.delete()
                        view_id = ''
                    else:
                        # El registro ya se guardó con la definición nueva: vuelve a la anterior,
                        # que es la que sigue en la base de datos
                        SqlView.objects.filter(pk=sql_view.pk).update(**previous)

            except Exception as e:
                logger.exception(str(e))
                if len(form.errors) == 0:
                    form.add_error(None, str(e))
    else:
        if sql_view is None:
            form = SqlViewForm(request.user)
        else:
            initial = {
                'from_tables': json.dumps(sql_view.json_def['from']),
                'fields': json.dumps(sql_view.json_def['fields']),
                'where_clause': json.dumps(sql_view.json_def.get('where', {})),
                'geometry': json.dumps(sql_view.json_def.get('geometry', {})),
                'pk_clause': json.dumps(sql_view.json_def.get('pk', {})),
            }
            form = SqlViewForm(request.user, initial=initial, instance=sql_view)
            view_id = sql_view.id
        if not request.user.is_superuser:
            form.fields['datastore'].queryset = (Datastore.objects.filter(created_by=request.user.username, type__startswith='v_') |
                  Datastore.objects.filter(defaultuserdatastore__username=request.user.username, type__startswith='v_')).order_by('name').distinct()
    return render(request, 'sqlview_add.html', {
            'form': form,
            'view_id': view_id,
            'is_update': is_update,
            'sql_view': sql_view,
        })

@login_required()
@require_http_methods(["POST", "HEAD"])
@staff_required
def sqlview_delete(request, view_id):
    if request.method == 'POST':
        try:
            view = SqlView.objects.get(pk=view_id)
            if not request.user.is_superuser and view.created_by != request.user.username:
                return HttpResponseForbidden(_('Not allowed'))
            i, params = view.datastore.get_db_connection()
            schema = params.get('schema', 'public')
            with i as c:
                c.delete_view(schema, view.name)
                c.delete_geoserver_view_pk_columns(schema, view.name)
            view.delete()
            return HttpResponseRedirect(reverse('sqlview_list'))
        except Exception as e:
            logger.exception(str(e))
            return HttpResponseBadRequest(_('Error deleting view: {0}').format(view_id))

@login_required()
@staff_required
def list_datastore_tables(request):
    """
    Lists the tables existing on a data store.
    """
    if 'id_datastore' in request.GET:
        id_ds = request.GET['id_datastore']
        ds = Datastore.objects.get(id=id_ds)
        if not utils.can_use_datastore(request.user, ds):
            return HttpResponseForbidden(json.dumps([]))
        if ds:
            c, params = ds.get_db_connection()
            i = utils.get_db_connect_from_datastore(ds)
            with c as i:
                schema = params.get('schema', 'public')
                tables = sorted(i.get_tables(schema))
                return HttpResponse(json.dumps(tables))
    return HttpResponseBadRequest()

@login_required()
@staff_required
def list_table_columns(request):
    """
    Lists the column names of a given table.

    Parameters
    ----------
    id_datastore: str
        The id of the datastore that contains the table
    table : str
        The table name
    """
    if 'id_datastore' in request.GET:
        id_ds = request.GET['id_datastore']
        table = request.GET['table']
        ds = Datastore.objects.get(id=id_ds)
        if not utils.can_use_datastore(request.user, ds):
            return HttpResponseForbidden(json.dumps([]))
        if ds:
            c, params = ds.get_db_connection()
            i = utils.get_db_connect_from_datastore(ds)
            with c as i:
                schema = params.get('schema', 'public')
                columns = sorted(i.get_fields(table, schema=schema))
                return HttpResponse(json.dumps(columns))
    return HttpResponseBadRequest()

@login_required()
@staff_required
def list_datastores_in_db(request):
    """
    Lists the datastores that belong to the same database
    as the provided datastore.
    """
    if 'id_datastore' in request.GET:
        id_ds = request.GET['id_datastore']
        ds = Datastore.objects.get(id=id_ds)
        if not utils.can_use_datastore(request.user, ds):
            return HttpResponseForbidden(json.dumps([]))
        params = json.loads(ds.connection_params)
        host = params.get('host')
        port = params.get('port')
        database = params.get('database')
        if request.user.is_superuser:
            datastore_list = Datastore.objects.filter(type__startswith='v_').order_by('name')
        else:
            datastore_list =  (Datastore.objects.filter(created_by=request.user.username, type__startswith='v_') |
                  Datastore.objects.filter(defaultuserdatastore__username=request.user.username, type__startswith='v_')).order_by('name').distinct()
        filtered_datastores = []
        for datastore in datastore_list:
            params = json.loads(datastore.connection_params)
            if params.get('host') == host and \
               params.get('port') == port and \
                params.get('database') == database:
                    filtered_datastores.append({"id": datastore.id, "name": str(datastore)})

        return HttpResponse(json.dumps(filtered_datastores))
    return HttpResponseBadRequest()

@public_api_throttle()
def test_dnie(request):
    cert_s_dn = request.META.get('HTTP_X_SSL_CLIENT_S_DN')
    print(request.META.get('HTTP_X_SSL_CLIENT_VERIFY'))
    if cert_s_dn:
        nif = ''
        for i in cert_s_dn.split(","):
            if i.startswith("serialNumber="):
                nif = i[len("serialNumber="):]
                if len(nif) != 9:
                    if len(nif) == 15:
                        prefix = 'IDCES-' # prefijo FNMT
                        if nif.startswith(prefix):
                            nif = nif[len(prefix):]
        response = "DNI: {}<br>S_DN: {}".format(nif, cert_s_dn)
        return HttpResponse(response)
    return HttpResponse("No autenticado")

@public_api_throttle()
def test_dnie2(request):
    # este método debe mostrar no validado ya que se accede por una URL que no activa el certificado
    return test_dnie(request)

def test_dnie_external(request):
    response = ""
    for header, value in request.headers.items():
        response += "{}: {}<br>".format(header, value)
    return HttpResponse(response)

@never_cache
@public_api_throttle('public_heavy', 'PUBLIC_API_HEAVY_RATE')
def download_layer_resources(request, workspace_name, layer_name):
    try:
        layer = Layer.objects.get(name=layer_name, datastore__workspace__name=workspace_name)
        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        authz = gs.getAuthorizationService()
        if not utils.can_read_layer(request, layer):
            return JsonResponse({"status": "error", "Error": "You are not allowed to read this layer"}, status=403)
        readable_ids = authz.get_readable_feature_ids(request, layer)
        layer_resources = LayerResource.objects.filter(layer=layer)
        if readable_ids is not None:
            layer_resources = layer_resources.filter(feature__in=readable_ids)
        paths = []
        for resource in layer_resources:
            localpath = resource.get_abspath()
            if os.path.exists(localpath):
                respath = f"{layer.id}_{layer.name}/{resource.feature}_{os.path.basename(resource.path)}"
                paths.append({
                    "fs": localpath,
                    "n": respath
                })

        # using zipfly and StreamingHttpResponse to stream the zip on the fly instead of creating
        # the file and then sending it
        zfly = zipfly.ZipFly(paths=paths)
        z = zfly.generator()

        # django streaming
        response = StreamingHttpResponse(z, content_type='application/octet-stream')
        # response = StreamingHttpResponse(z, content_type='application/zip')
        response['Content-Disposition'] = f"attachment; filename={layer.id}_{layer.name}.zip"
        return response
    except Layer.DoesNotExist:
        return JsonResponse({"status": "error", "Error": 'Layer not found'}, status=404)
    except Exception as e:
        return JsonResponse({"status": "error", "Error": str(e)}, status=500)


@login_required
@superuser_required
def get_topology_available_layers(request, layer_id):
    """
    Obtiene todas las capas disponibles de la misma base de datos que la capa actual.
    Solo devuelve capas que tengan geometría, en formato datastore:nombretabla.
    Solo accesible para superusuarios.
    """
    if request.method == 'GET':
        try:
            # Obtener la capa actual
            current_layer = Layer.objects.get(pk=layer_id)
            current_datastore = current_layer.datastore
            
            # Obtener parámetros de conexión de la capa actual
            current_params = json.loads(current_datastore.connection_params)
            current_host = current_params.get('host')
            current_port = current_params.get('port')
            current_database = current_params.get('database')
            
            # Buscar todos los datastores con los mismos parámetros de conexión
            available_layers = []
            seen_layer_ids = set()
            
            for datastore in Datastore.objects.all():
                try:
                    ds_params = json.loads(datastore.connection_params)
                    # Comparar host, port y database (excluyendo schema)
                    if (ds_params.get('host') == current_host and 
                        ds_params.get('port') == current_port and 
                        ds_params.get('database') == current_database):
                        
                        # Obtener conexión a la base de datos
                        i, params = datastore.get_db_connection()
                        schema = params.get('schema', 'public')
                        
                        # Obtener todas las tablas con geometría de este esquema
                        with i:
                            geom_tables_info = i.get_geometry_columns_info(schema=schema)
                            
                            for table_info in geom_tables_info:
                                table_schema, table_name, geom_column, coord_dimension, srid, geom_type, key_column, fields = table_info
                                
                                # Crear identificador único: datastore:tabla
                                layer_identifier = f"{datastore.name}:{table_name}"
                                
                                # Excluir la capa actual (comparar tanto por datastore:tabla como por nombre directo)
                                if (layer_identifier == f"{current_datastore.name}:{current_layer.source_name}" or 
                                    table_name == current_layer.source_name):
                                    continue

                                # Skip duplicates (e.g. tables with multiple geometry columns)
                                if layer_identifier in seen_layer_ids:
                                    continue
                                seen_layer_ids.add(layer_identifier)
                                
                                # Usar formato datastore:nametable para el display
                                display_name = layer_identifier
                                
                                # Verificar si existe una capa Layer para esta tabla (para metadatos adicionales)
                                layer_title = None
                                try:
                                    existing_layer = Layer.objects.filter(
                                        datastore=datastore, 
                                        source_name=table_name
                                    ).first()
                                    if existing_layer:
                                        layer_title = existing_layer.title
                                except:
                                    pass
                                
                                available_layers.append({
                                    'id': layer_identifier,
                                    'name': display_name,  # datastore:nametable format
                                    'table_name': table_name,
                                    'schema': table_schema,
                                    'datastore': datastore.name,
                                    'geom_type': geom_type,
                                    'workspace': datastore.workspace.name,
                                    'layer_title': layer_title  # Título de la capa si existe
                                })
                                
                except Exception as e:
                    # Si hay error al procesar un datastore, continuar con el siguiente
                    logger.warning(f"Error procesando datastore {datastore.name}: {str(e)}")
                    continue
            
            # Ordenar por nombre para mejor experiencia de usuario
            available_layers.sort(key=lambda x: x['name'])
            
            return JsonResponse({
                'status': 'success',
                'layers': available_layers,
                'current_layer_id': layer_id,
                'current_layer_name': f"{current_datastore.name}:{current_layer.source_name}",
                'total': len(available_layers)
            })
            
        except Layer.DoesNotExist:
            return JsonResponse({
                'status': 'error', 
                'message': 'Layer not found'
            }, status=404)
        except Exception as e:
            logger.error(f"Error in get_topology_available_layers: {str(e)}")
            return JsonResponse({
                'status': 'error', 
                'message': 'Internal server error'
            }, status=500)
    
    return JsonResponse({
        'status': 'error', 
        'message': 'Method not allowed'
    }, status=405)



@login_required
@superuser_required
def get_topology_rules(request, layer_id):
    """
    Obtiene las reglas topológicas existentes para una capa específica.
    Solo accesible para superusuarios.
    """
    if request.method == 'GET':
        try:
            # Obtener la capa
            layer = Layer.objects.get(pk=layer_id)
            
            # Valores por defecto
            rules_data = {
                'no_overlap': False,
                'no_gaps': False,
                'must_be_covered_by': False,
                'covered_by_layer': '',
                'must_not_overlap_with': False,
                'overlap_layers': [],
                'must_be_contiguous': False,
                'contiguous_tolerance': 1.0
            }
            
            active_rules_count = 0
            
            try:
                # Obtener la configuración de topología para esta capa
                topology_config = LayerTopologyConfiguration.objects.get(layer=layer)
                
                # Función auxiliar para convertir de schema.tabla a datastore:tabla
                def convert_to_display_format(layer_name):
                    """
                    Convierte de formato 'schema.tabla' a 'datastore:tabla' para mostrar en el frontend
                    """
                    if not layer_name or '.' not in layer_name:
                        return layer_name
                    
                    try:
                        schema, table_name = layer_name.split('.', 1)
                        # Buscar un datastore que use este schema
                        for datastore in Datastore.objects.all():
                            try:
                                params = json.loads(datastore.connection_params)
                                if params.get('schema', 'public') == schema:
                                    return f"{datastore.name}:{table_name}"
                            except:
                                continue
                        # Si no se encuentra, devolver el original
                        return layer_name
                    except Exception as e:
                        logger.warning(f"Error convirtiendo formato de visualización {layer_name}: {str(e)}")
                        return layer_name
                
                # Convertir covered_by_layer a formato de visualización
                covered_by_layer_display = convert_to_display_format(topology_config.covered_by_layer or '')
                
                # Convertir overlap_layers a formato de visualización
                overlap_layers_display = []
                for layer_name in topology_config.overlap_layers:
                    converted = convert_to_display_format(layer_name)
                    if converted:
                        overlap_layers_display.append(converted)
                
                # Actualizar con los datos guardados (convertidos para visualización)
                rules_data = {
                    'no_overlap': topology_config.no_overlap,
                    'no_gaps': topology_config.no_gaps,
                    'must_be_covered_by': topology_config.must_be_covered_by,
                    'covered_by_layer': covered_by_layer_display,
                    'must_not_overlap_with': topology_config.must_not_overlap_with,
                    'overlap_layers': overlap_layers_display,
                    'must_be_contiguous': topology_config.must_be_contiguous,
                    'contiguous_tolerance': topology_config.contiguous_tolerance
                }
                active_rules_count = topology_config.get_active_rules_count()
                
            except LayerTopologyConfiguration.DoesNotExist:
                # No hay configuración guardada, usar valores por defecto
                pass
            
            return JsonResponse({
                'status': 'success',
                'rules': rules_data,
                'layer_id': layer_id,
                'total_rules': active_rules_count
            })
            
        except Layer.DoesNotExist:
            return JsonResponse({
                'status': 'error',
                'message': 'Layer not found'
            }, status=404)
        except Exception as e:
            logger.error(f"Error getting topology rules: {str(e)}")
            return JsonResponse({
                'status': 'error',
                'message': 'Internal server error'
            }, status=500)
    
    return JsonResponse({
        'status': 'error',
        'message': 'Method not allowed'
    }, status=405)


@login_required()
@require_http_methods(["POST", "PUT"])
@superuser_required
def update_topology_rules(request, layer_id):
    """
    Actualiza las reglas de topología para una capa específica.
    Solo accesible para superusuarios.
    """
    try:
        layer = Layer.objects.get(id=layer_id)
        if not utils.can_manage_layer(request, layer):
            return JsonResponse({'error': 'Permission denied'}, status=403)
        
        # Validar que es una request JSON (no formulario)
        if not request.body:
            return JsonResponse({'error': 'Request body is required'}, status=400)
        
        # Parsear y validar JSON básico
        try:
            data = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({'error': 'Invalid JSON data'}, status=400)
        
        # Validar campos requeridos y tipos (solo para API JSON)
        required_fields = ['no_overlap', 'no_gaps', 'must_be_covered_by', 'must_not_overlap_with', 'must_be_contiguous']
        for field in required_fields:
            if field not in data:
                return JsonResponse({'error': f'Missing required field: {field}'}, status=400)
            if not isinstance(data[field], bool):
                return JsonResponse({'error': f'Field {field} must be boolean'}, status=400)
        
        # Validar campos opcionales
        if 'covered_by_layer' in data and not isinstance(data['covered_by_layer'], str):
            return JsonResponse({'error': 'covered_by_layer must be string'}, status=400)
        
        if 'overlap_layers' in data and not isinstance(data['overlap_layers'], list):
            return JsonResponse({'error': 'overlap_layers must be array'}, status=400)
        
        if 'contiguous_tolerance' in data:
            try:
                float(data['contiguous_tolerance'])
            except (ValueError, TypeError):
                return JsonResponse({'error': 'contiguous_tolerance must be numeric'}, status=400)
        
        # Guardar configuración de topología y aplicar triggers
        topology_config = _save_layer_topology_rules(request, layer)
        
        # Devolver la configuración actualizada
        response_data = {
            'status': 'success',
            'message': 'Topology rules updated successfully',
            'layer_id': layer.id,
            'configuration': {
                'no_overlap': topology_config.no_overlap,
                'no_gaps': topology_config.no_gaps,
                'must_be_covered_by': topology_config.must_be_covered_by,
                'covered_by_layer': topology_config.covered_by_layer,
                'must_not_overlap_with': topology_config.must_not_overlap_with,
                'overlap_layers': topology_config.overlap_layers,
                'must_be_contiguous': topology_config.must_be_contiguous,
                'contiguous_tolerance': topology_config.contiguous_tolerance,
                'active_rules_count': topology_config.get_active_rules_count()
            }
        }
        
        return JsonResponse(response_data)
        
    except Layer.DoesNotExist:
        return JsonResponse({'error': 'Layer not found'}, status=404)
    except ValueError as e:
        return JsonResponse({'error': f'Validation error: {str(e)}'}, status=400)
    except Exception as e:
        logger.error(f"Error updating topology rules for layer {layer_id}: {str(e)}")
        return JsonResponse({'error': 'Internal server error'}, status=500)


def _get_topology_trigger_names(layer, rule_type):
    """
    Obtiene los nombres de función y trigger para eliminación sin necesidad de validar parámetros completos
    """
    try:
        # Obtener información básica de la capa
        i, source_name, schema = layer.get_db_connection()
        table_name = layer.name.replace(':', '_')
        
        # Nombres únicos para funciones y triggers
        function_name_simple = f"{rule_type}_{table_name.lower()}"
        function_name = f"{schema}.{function_name_simple}"
        trigger_name = f"trigger_{rule_type}_{table_name.lower()}"
        full_table_name = f"{schema}.{table_name}"
        
        return {
            'function_name': function_name,
            'function_name_simple': function_name_simple,
            'trigger_name': trigger_name,
            'table_name': full_table_name,
            'schema': schema
        }
        
    except Exception as e:
        logger.error(f"Error obteniendo nombres de trigger {rule_type}: {str(e)}")
        return None

def _remove_topology_trigger(layer, rule_type, **kwargs):
    """
    Elimina un trigger topológico de una capa
    """
    try:
        # Para eliminación, solo necesitamos los nombres, no toda la generación de SQL
        trigger_info = _get_topology_trigger_names(layer, rule_type)
        if not trigger_info:
            return False
        
        # Obtener conexión a la base de datos
        i, source_name, schema = layer.get_db_connection()
        
        with i as conn:
            # Establecer search_path para asegurar el esquema correcto
            conn.cursor.execute(f"SET search_path TO {trigger_info['schema']}, public;")
            return _remove_topology_trigger_internal(conn, trigger_info)
            
    except Exception as e:
        logger.error(f"Error eliminando trigger {rule_type} para capa {layer.id}: {str(e)}")
        return False
    
@login_required()
@staff_required
def db_fill_link_field(request):
    if request.method == 'POST':
        try:
            layer_id = request.POST.get('layer_id')
            new_field_name = request.POST.get('new_field_name')
            related_field_name = request.POST.get('related_field_name')
            
            if not all([layer_id, new_field_name, related_field_name]):
                logger.error(f"Missing required parameters: layer_id={layer_id}, new_field_name={new_field_name}, related_field_name={related_field_name}")
                return utils.get_exception(400, 'Missing required parameters: layer_id, new_field_name, related_field_name')
            
            layer = Layer.objects.get(id=layer_id)
            
            if not utils.can_manage_layer(request, layer):
                return HttpResponseForbidden('{"response": "Not authorized"}', content_type='application/json')
            
            if not (layer.datastore.type == 'v_PostGIS'):
                return utils.get_exception(400, 'Only PostGIS layers are supported')
            
            params = json.loads(layer.datastore.connection_params)
            schema = params.get('schema', 'public')
            
            iconn = Introspect(database=params['database'], host=params['host'], port=params['port'], user=params['user'], password=params['passwd'])
            
            # Pequeño delay para asegurar que el campo recién creado esté disponible
            time.sleep(1)
            
            updated_records = 0
            with iconn as con:
                try:
                    fields_info = con.get_fields_info(layer.source_name, schema)
                    
                    related_field_exists = any(field['name'] == related_field_name for field in fields_info)
                    new_field_exists = any(field['name'] == new_field_name for field in fields_info)
                                  
                    if not related_field_exists:
                        return utils.get_exception(400, f'Related field "{related_field_name}" does not exist')
                    
                    if not new_field_exists:
                        return utils.get_exception(400, f'New field "{new_field_name}" does not exist')
                        
                except Exception as e:
                    logger.error(f'Error getting fields info: {str(e)}')
                    return utils.get_exception(500, f'Error getting table fields info: {str(e)}')
                
                try:
                    query = sql.SQL("""
                        SELECT ogc_fid, {related_field}
                        FROM {schema}.{table}
                        WHERE {related_field} IS NOT NULL AND {related_field} != ''
                    """).format(
                        related_field=sql.Identifier(related_field_name),
                        schema=sql.Identifier(schema),
                        table=sql.Identifier(layer.source_name)
                    )
                    
                    results = con.custom_query(query)
                    
                    if not results:
                        return HttpResponse(json.dumps({
                            'status': 'success',
                            'message': 'No records found with non-null related field values',
                            'updated_records': 0
                        }), content_type='application/json')
                        
                except Exception as e:
                    logger.error(f'Error executing query: {str(e)}')
                    return utils.get_exception(500, f'Error executing query: {str(e)}')
                
                try:
                    for row in results:
                        ogc_fid = row[0]
                        related_value = row[1]
                        
                        link_url = f'/api/v1/layers/{layer_id}/{ogc_fid}/linkurl/{new_field_name}/'
                        
                        update_query = sql.SQL("""
                            UPDATE {schema}.{table}
                            SET {new_field} = %s
                            WHERE ogc_fid = %s
                        """).format(
                            schema=sql.Identifier(schema),
                            table=sql.Identifier(layer.source_name),
                            new_field=sql.Identifier(new_field_name)
                        )
                        
                        try:
                            con.custom_no_return_query(update_query, (link_url, ogc_fid))
                            updated_records += 1
                        except Exception as e:
                            logger.warning(f'Error updating record {ogc_fid} for field {new_field_name}: {str(e)}')
                            continue
                            
                except Exception as e:
                    logger.error(f'Error in update loop: {str(e)}')
                    return utils.get_exception(500, f'Error in update loop: {str(e)}')
                
                # Recargar la capa para reflejar los cambios
                try:
                    gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
                    gs.reload_featuretype(layer, nativeBoundingBox=False, latLonBoundingBox=False)
                    gs.reload_nodes()
                except Exception as e:
                    logger.warning(f'Warning: Could not reload layer in GeoServer: {str(e)}')
            
            try:
                iconn.close()
            except Exception as e:
                logger.warning(f'Warning: Could not close database connection: {str(e)}')
            
            return HttpResponse(json.dumps({
                'status': 'success',
                'message': f'Successfully updated {updated_records} records',
                'updated_records': updated_records
            }), content_type='application/json')
            
        except Layer.DoesNotExist:
            logger.error(f'Layer with id {layer_id} not found')
            return utils.get_exception(404, f'Layer with id {layer_id} not found')
        except Exception as e:
            logger.exception(f'Error filling link field: {str(e)}')
            return utils.get_exception(500, f'Error filling link field: {str(e)}')
    
    logger.error(f'Invalid request method: {request.method}. Only POST is allowed.')
    return utils.get_exception(400, 'Only POST method is allowed')


@login_required()
@staff_required
def api_segex_entities(request):
    """
    Endpoint para obtener la lista de entidades (municipios) de SEGEX.
    Parámetros GET:
    - domain: 'PRO' (producción) o 'PRE' (preproducción)
    """
    import requests as http_requests
    
    domain = request.GET.get('domain', 'PRO')
    
    if domain == 'PRE':
        url = 'https://pre-02000.sedipualba.es/apisegex/Georef/ListEntidades'
    else:
        url = 'https://02000.sedipualba.es/apisegex/Georef/ListEntidades'
    
    try:
        r = http_requests.get(url, timeout=30)
        
        if r.status_code == 200:
            entities = []
            for item in r.json():
                entities.append({
                    'id': item['Id'],
                    'description': item['Descripcion']
                })
            return JsonResponse({'success': True, 'entities': entities})
        else:
            return JsonResponse({
                'success': False, 
                'error': f'Error from SEGEX API: {r.status_code}'
            })
    except Exception as e:
        logger.exception('Error fetching SEGEX entities')
        return JsonResponse({'success': False, 'error': str(e)})


# ============================================================================
# Attributions management
# ============================================================================

from .models import AttributionConfig, AttributionLink, AttributionAttachment, \
    AttributionProjectMembership
from .forms_attributions import AttributionConfigForm


def _attr_modal_section_labels():
    """Etiquetas para la lista de ordenación del modal (panel de control)."""
    return {
        'logo': gettext('Logo'),
        'copyright': gettext('Copyright notice'),
        'other': gettext('Others'),
        'help': gettext('Help'),
        'contact': gettext('Contact information'),
        'legal': gettext('Legal notice'),
        'links': gettext('Useful links'),
        'attachments': gettext('Attachments'),
    }


def _attr_resolve_modal_section_order(form, base):
    """Orden de bloques coherente con el campo oculto del formulario y la BD."""
    raw = ''
    if getattr(form, 'data', None) is not None and form.is_bound:
        raw = (form.data.get('modal_section_order_json') or '').strip()
    if not raw:
        val = form['modal_section_order_json'].value()
        if isinstance(val, str):
            raw = val.strip()
    if raw:
        try:
            return utils.normalize_attributions_modal_section_order(json.loads(raw))
        except (ValueError, TypeError):
            pass
    if base is not None:
        return utils.normalize_attributions_modal_section_order(base.modal_section_order)
    return utils.normalize_attributions_modal_section_order([])


def _attr_redirect_to_list():
    return HttpResponseRedirect(reverse('attributions_list'))


def _attr_apply_links_and_attachments(request, config):
    """
    Procesa los listados dinámicos de links y attachments enviados por el form
    completo. Espera campos POST con prefijo 'link_url[]', 'link_description[]',
    'attachment_internal_path[]', 'attachment_public_url[]', 'attachment_description[]'.
    Sustituye los registros existentes por los enviados.
    """
    link_urls = request.POST.getlist('link_url[]')
    link_descs = request.POST.getlist('link_description[]')

    config.links.all().delete()
    for idx, url in enumerate(link_urls):
        if not url or not url.strip():
            continue
        desc = link_descs[idx] if idx < len(link_descs) else ''
        safe_url = strip_tags(url).strip()
        safe_desc = strip_tags((desc or '')).strip()
        if not safe_url:
            continue
        AttributionLink.objects.create(
            config=config,
            url=safe_url,
            description=safe_desc,
            order=idx,
        )

    att_paths = request.POST.getlist('attachment_internal_path[]')
    att_pub_urls = request.POST.getlist('attachment_public_url[]')
    att_descs = request.POST.getlist('attachment_description[]')

    config.attachments.all().delete()
    for idx, internal_path in enumerate(att_paths):
        if not internal_path or not internal_path.strip():
            continue
        public_url = att_pub_urls[idx] if idx < len(att_pub_urls) else ''
        description = att_descs[idx] if idx < len(att_descs) else ''
        safe_internal_path = strip_tags(internal_path).strip()
        safe_public_url = strip_tags((public_url or '')).strip()
        safe_description = strip_tags((description or '')).strip()
        if not safe_internal_path:
            continue
        if not safe_public_url:
            safe_public_url = utils.build_attributions_public_url(safe_internal_path)
        AttributionAttachment.objects.create(
            config=config,
            internal_path=safe_internal_path,
            public_url=safe_public_url,
            description=safe_description,
            order=idx,
        )


def _attr_apply_membership(request, config):
    """
    Aplica/actualiza la N:M de proyectos para configuraciones genéricas según
    los checkboxes 'attr_project_ids[]'. Si la config no es genérica o la opción
    'apply_to_all_projects' está activada, se elimina cualquier membership.
    """
    config.project_memberships.all().delete()

    if not config.is_generic:
        return
    if config.apply_to_all_projects:
        return

    selected_ids = request.POST.getlist('attr_project_ids[]')
    valid_projects = Project.objects.filter(id__in=selected_ids)
    for project in valid_projects:
        AttributionProjectMembership.objects.get_or_create(
            config=config,
            project=project,
        )


def _attr_get_form_context(form, config=None, source=None):
    """
    Construye el contexto que necesita el template attributions_form.html.
    `source` es la configuración genérica usada como plantilla cuando se está
    creando una configuración específica con la opción "Copiar configuración
    genérica".
    """
    base = source if source is not None else config
    if base is not None:
        links = list(base.links.all().order_by('order', 'id'))
        attachments = list(base.attachments.all().order_by('order', 'id'))
    else:
        links = []
        attachments = []

    if config is not None and config.pk and source is None:
        selected_project_ids = list(
            AttributionProjectMembership.objects
            .filter(config=config)
            .values_list('project_id', flat=True)
        )
    elif source is not None and source.is_generic:
        selected_project_ids = list(
            AttributionProjectMembership.objects
            .filter(config=source)
            .values_list('project_id', flat=True)
        )
    else:
        selected_project_ids = []

    modal_order = _attr_resolve_modal_section_order(form, base)
    labels = _attr_modal_section_labels()
    order_display = [(sid, labels[sid]) for sid in modal_order]

    return {
        'form': form,
        'attr_config': config,
        'projects': Project.objects.all().order_by('name'),
        'generic_configs': AttributionConfig.objects.filter(
            kind=AttributionConfig.KIND_GENERIC,
        ).order_by('name'),
        'attr_links': links,
        'attr_attachments': attachments,
        'attr_selected_project_ids': selected_project_ids,
        'attr_modal_section_order_display': order_display,
        'fm_directory': FILEMANAGER_DIRECTORY + "/",
    }


@login_required()
@require_safe
@superuser_required
def attributions_list(request):
    configs = AttributionConfig.objects.all().order_by('-updated_at')
    has_generic = configs.filter(kind=AttributionConfig.KIND_GENERIC).exists()
    return render(request, 'attributions_list.html', {
        'configs': configs,
        'has_generic': has_generic,
    })


@login_required()
@superuser_required
@require_http_methods(["GET", "POST"])
def attributions_add(request):
    source = None
    source_id = request.GET.get('source') or request.POST.get('source')
    if source_id:
        try:
            source = AttributionConfig.objects.get(id=int(source_id))
        except (AttributionConfig.DoesNotExist, ValueError):
            source = None

    if request.method == 'POST':
        form = AttributionConfigForm(request.POST)
        if form.is_valid():
            config = form.save(commit=False)
            config.created_by = request.user.username
            config.save()
            _attr_apply_membership(request, config)
            _attr_apply_links_and_attachments(request, config)
            messages.success(request, gettext('Attributions configuration created successfully.'))
            return _attr_redirect_to_list()
        return render(request, 'attributions_form.html', _attr_get_form_context(form, source=source))

    initial = {
        'modal_section_order_json': json.dumps(
            utils.normalize_attributions_modal_section_order([])
        ),
    }
    if source is not None:
        initial.update({
            'name': '',
            'description': source.description,
            'other_title': source.other_title,
            'other_text': source.other_text,
            'logo_internal_path': source.logo_internal_path,
            'logo_public_url': source.logo_public_url,
            'kind': AttributionConfig.KIND_PROJECT_SPECIFIC,
            'apply_to_all_projects': False,
            'is_active': True,
            'copyright_notice': source.copyright_notice,
            'help_text': source.help_text,
            'contact_organization': source.contact_organization,
            'contact_person': source.contact_person,
            'contact_address': source.contact_address,
            'contact_phone': source.contact_phone,
            'contact_email': source.contact_email,
            'legal_notice': source.legal_notice,
            'modal_section_order_json': json.dumps(
                utils.normalize_attributions_modal_section_order(source.modal_section_order)
            ),
        })
    form = AttributionConfigForm(initial=initial)
    return render(request, 'attributions_form.html', _attr_get_form_context(form, source=source))


@login_required()
@superuser_required
@require_http_methods(["GET", "POST"])
def attributions_edit(request, attr_id):
    config = get_object_or_404(AttributionConfig, id=attr_id)

    if request.method == 'POST':
        form = AttributionConfigForm(request.POST, instance=config)
        if form.is_valid():
            config = form.save()
            _attr_apply_membership(request, config)
            _attr_apply_links_and_attachments(request, config)
            messages.success(request, gettext('Attributions configuration updated successfully.'))
            return _attr_redirect_to_list()
        return render(request, 'attributions_form.html', _attr_get_form_context(form, config=config))

    form = AttributionConfigForm(instance=config)
    return render(request, 'attributions_form.html', _attr_get_form_context(form, config=config))


@login_required()
@superuser_required
@require_POST
def attributions_delete(request, attr_id):
    try:
        config = AttributionConfig.objects.get(id=attr_id)
        config.delete()
        return JsonResponse({'success': True})
    except AttributionConfig.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'not_found'}, status=404)
    except Exception as e:
        logger.exception('Error deleting attributions config')
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required()
@superuser_required
def attributions_clone(request, attr_id):
    """Inicia la creación de una configuración nueva pre-rellenada con los
    datos de `attr_id` (típicamente una genérica). Redirige al formulario de
    creación con el parámetro `?source=<id>`."""
    get_object_or_404(AttributionConfig, id=attr_id)
    return HttpResponseRedirect(reverse('attributions_add') + '?source={}'.format(attr_id))


@public_api_throttle()
def attributions_public_download(request, file_path):
    """
    Sirve sin autenticación un archivo adjunto de atribuciones. Replica el
    patrón de plugin_vinya: el path es relativo a FILEMANAGER_DIRECTORY y se
    valida con Path para impedir traversal. La razón para servirlo público es
    que estos contenidos son legalmente "para difusión" (avisos copyright,
    licencias) y los proyectos pueden ser privados.

    internal_path en BD puede ser absoluta (/opt/.../data/f.pdf) o duplicar el
    prefijo del directorio del FM en la URL; se normaliza siempre con
    normalize_attributions_filemanager_relative_path.
    """
    from pathlib import Path

    raw_path = (file_path or '').strip().lstrip('/')
    if not raw_path:
        return HttpResponseNotFound()

    norm_rel = utils.normalize_attributions_filemanager_relative_path(raw_path)
    if not norm_rel:
        return HttpResponseNotFound()

    full_path = os.path.normpath(os.path.join(FILEMANAGER_DIRECTORY, norm_rel))

    fm_root = Path(FILEMANAGER_DIRECTORY).resolve()
    try:
        resolved = Path(full_path).resolve()
    except Exception:
        return HttpResponseNotFound()

    if fm_root not in resolved.parents and resolved != fm_root:
        logger.warning('Attributions download attempt outside FILEMANAGER_DIRECTORY: %s', full_path)
        return HttpResponseNotFound()

    if not resolved.is_file():
        return HttpResponseNotFound()

    if not (
        utils.attributions_attachment_matches_relative_path(norm_rel)
        or utils.attributions_logo_matches_relative_path(norm_rel)
    ):
        logger.warning('Attributions download attempt of an unreferenced resource: %s', norm_rel)
        return HttpResponseNotFound()

    filename = os.path.basename(str(resolved))
    return sendfile(request, str(resolved), attachment=True, attachment_filename=filename)


@login_required()
@staff_required
@require_safe
def download_clip_fields(request):
    """Fields and polygon check of a datastore table, for the layer form "Clip" tab."""
    datastore = Datastore.objects.filter(id=request.GET.get('datastore_id') or 0).first()
    table = (request.GET.get('table') or '').strip()
    if datastore is None or not table:
        return JsonResponse({'fields': [], 'is_polygon': False})
    if not utils.can_use_datastore(request, datastore):
        return JsonResponse({'fields': [], 'is_polygon': False}, status=403)
    return JsonResponse({
        'fields': download_clip.table_attribute_fields(datastore, table),
        'is_polygon': download_clip.table_has_polygon_geometry(datastore, table),
    })


def _layer_clip_context(layer=None):
    entry = DownloadClipLayer.objects.filter(layer=layer).first() if layer is not None else None
    return {
        'enabled': entry is not None,
        'label': entry.label if entry else '',
        'order': entry.order if entry else 100,
        'filter_fields': entry.filter_fields if entry else [],
    }


def _posted_clip_context(request):
    return {
        'enabled': 'download_clip_enabled' in request.POST,
        'label': request.POST.get('download_clip_label', ''),
        'order': request.POST.get('download_clip_order') or 100,
        'filter_fields': download_clip.posted_clip_filter_fields(request.POST),
    }
