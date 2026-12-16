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

from gvsigol_auth import auth_backend
from django import apps
from django.core.mail import send_mail
from django.utils.encoding import force_str
from django.utils.translation import gettext as _
from gvsigol_core.models import Project, ProjectRole, ProjectLayerGroup, Application, ApplicationRole, UserHomeOrder
from gvsigol_services.models import LayerGroup, Layer, LayerGroupRole
from gvsigol_services.authorization import can_use_layergroup
from gvsigol import settings
from gvsigol_core.settings import NEU_AXIS_ORDER_SRSS
import json
import re
import psycopg2
import os
import importlib
import gvsigol
from iso639 import languages
from django.core.validators import URLValidator
import logging
import sys
import datetime
import unicodedata
from threading import Lock
from urllib.parse import urlparse, unquote
logger = logging.getLogger("gvsigol")


def can_read_project(request, project):
    """
    Checks whether the user has permissions to read provied project.
    It accepts a project instance, a project name or a project id.
    """
    try:
        if isinstance(project, str):
            project = Project.objects.get(name=project)
        elif isinstance(project, int):
            project = Project.objects.get(pk=project)
        return project.can_read(request)
    except Exception as e:
        print(e)
    return False

def can_manage_project(request, project):
    try:
        if request.user.is_superuser:
            return True
        if isinstance(project, str):
            project = Project.objects.get(name=project)
        elif isinstance(project, int):
            project = Project.objects.get(pk=project)
        if project.created_by == request.user.username:
            return True
    except Exception as e:
        print(e)
    return False

def get_checked_project_roles(read_roles, manage_roles, creator_user_role=None):
    role_list = auth_backend.get_all_roles_details(exclude_system=True)
    roles = []
    admin_roles = [ auth_backend.get_admin_role()]
    for role in role_list:
        if role['name'] not in admin_roles:
            for read_role in read_roles:
                if read_role == role['name']:
                    role['read_checked'] = True

            for manage_role in manage_roles:
                if manage_role == role['name']:
                    role['manage_checked'] = True
            if creator_user_role is not None and role['name'] == creator_user_role:
                role['read_checked'] = True
                role['manage_checked'] = True
            roles.append(role)
    return roles

def get_all_roles_checked_by_project(project, creator_user_role=None):
    if project:
        read_roles = ProjectRole.objects.filter(project=project, permission=ProjectRole.PERM_READ).values_list('role', flat=True)
        manage_roles = ProjectRole.objects.filter(project=project, permission=ProjectRole.PERM_MANAGE).values_list('role', flat=True)
    else:
        read_roles = []
        manage_roles = []
    return get_checked_project_roles(read_roles, manage_roles, creator_user_role=creator_user_role)


def get_all_roles_checked_by_application(application):
    role_list = auth_backend.get_all_roles_details()
    roles_by_application = ApplicationRole.objects.filter(application_id=application.id)
    roles = []
    for role in role_list:
        if role['name'] != 'admin':
            for gbu in roles_by_application:
                if gbu.role == role['name']:
                    role['checked'] = True
            roles.append(role)
    return roles

def get_all_layer_groups_checked_by_project(request, project):
    
    groups_list = None
    groups_list = LayerGroup.objects.all()
    layer_groups_by_project = ProjectLayerGroup.objects.filter(project_id=project.id)
    
    layer_groups = []
    for g in groups_list:
        if g.name != '__default__':
            layer_group = {}
            for lgba in layer_groups_by_project:
                if lgba.layer_group_id == g.id:
                    layer_group['checked'] = True
                    layer_group['baselayer_group'] = lgba.baselayer_group
                    layer_group['selectable'] = bool(lgba.selectable) and not lgba.baselayer_group
                    if lgba.baselayer_group:
                        layer_group['default_baselayer'] = lgba.default_baselayer
            if can_use_layergroup(request, g, LayerGroupRole.PERM_INCLUDEINPROJECTS):
                layer_group['editable'] = True
            elif layer_group.get('checked'):
                layer_group['editable'] = False
            else:
                # skip any group not created by the user nor previously checked
                continue
            layer_group['id'] = g.id
            layer_group['name'] = g.name
            layer_group['title'] = g.title
            layer_groups.append(layer_group)
            
    for aux in layer_groups:
        if not 'baselayer_group' in aux:
            aux['baselayer_group'] = False
        if not aux.get('selectable'):
            aux['selectable'] = False
        
    return layer_groups

def get_json_toc(project_layergroups, base_group=None, layergroup_order={}):
    toc = {}
    group_count = 1
    order_dict = {}
    for lg in layergroup_order.values():
        if lg.get('order') is not None:
            order_dict[lg.get('name')] = lg.get('order')


    for lg in project_layergroups:
        toc_layergroup = {}
        layer_group = LayerGroup.objects.get(id=lg)
        if base_group == layer_group.id:
            order = 500
        else:
            order = order_dict.get(layer_group.name, group_count * 1000)
        toc_layergroup['name'] = layer_group.name
        toc_layergroup['title'] = layer_group.title
        toc_layergroup['order'] = order
        
        toc_layers = {}
        layers_in_group = Layer.objects.filter(layer_group_id=layer_group.id).order_by("order", "id")
        layer_count = 1
        for l in layers_in_group: 
            toc_layers[l.name] = {
                'name': l.name,
                'title': l.title,
                'order': order + layer_count
            }
            layer_count += 1
        toc_layergroup['layers'] = toc_layers
        toc[layer_group.name] = toc_layergroup
        group_count += 1
        
    return json.dumps(toc)

def toc_add_layergroups(toc_structure, layer_groups): 
    json_toc = json.loads(toc_structure)
    indexes = []
    for key in json_toc:
        indexes.append(int(json_toc.get(key).get('order')))
    if len(indexes) <= 0:
        count1 = 1
    else:
        count1 = (max(indexes) / 1000) + 1
    for lg in layer_groups:
        lg_count = count1 * 1000
        toc_layergroup = {}
        layer_group = LayerGroup.objects.get(id=lg)
        toc_layergroup['name'] = layer_group.name
        toc_layergroup['title'] = layer_group.title
        toc_layergroup['order'] = lg_count
        
        toc_layers = {}
        layers_in_group = Layer.objects.filter(layer_group_id=layer_group.id).order_by("order", "id")
        count2 = 1
        for l in layers_in_group: 
            toc_layers[l.name] = {
                'name': l.name,
                'title': l.title,
                'order': lg_count + count2
            }
            count2 += 1
        toc_layergroup['layers'] = toc_layers
        json_toc[layer_group.name] = toc_layergroup
        count1 += 1
        
    return json.dumps(json_toc)

def toc_update_layer_group(old_layergroup, old_name, new_name, title): 
    projects_by_layergroup = ProjectLayerGroup.objects.filter(layer_group=old_layergroup)
    for p in projects_by_layergroup:
        if p.project.toc_order:
            toc = json.loads(p.project.toc_order)
            try:
                toc[old_name]['name'] = new_name
                toc[old_name]['title'] = title
                toc[new_name] = toc.pop(old_name)
            except Exception as e:
                if old_name == '__default_baselayergroup__':
                    toc[old_name] = {
                        "layers": {}, 
                        "order": 990000, 
                        "name": old_name, 
                        "title": title
                    }
                pass
            try:
                assigned_groups = [ plg.layer_group.id for plg in ProjectLayerGroup.objects.filter(project=p.project).distinct()]
                try:
                    baselayer_plg = ProjectLayerGroup.objects.get(project=p.project, baselayer_group=True)
                    baselayer_group = baselayer_plg.layer_group.id
                except:
                    baselayer_group = None
                p.project.toc_order = get_json_toc(assigned_groups, baselayer_group, toc)
            except:
                logger.exception("Error updating project toc_order")
                p.project.toc_order = json.dumps(toc)
            p.project.save()
            
   
def toc_remove_layergroups(toc_structure, layer_groups): 
    if not toc_structure:
        return json.dumps({})
    json_toc = json.loads(toc_structure)
    for lg in layer_groups:
        layergroup = LayerGroup.objects.get(id=lg)
        if layergroup.name in json_toc:
            del json_toc[layergroup.name]
            
    return json.dumps(json_toc)

def toc_add_layer(layer): 
    projects_by_layergroup = ProjectLayerGroup.objects.filter(layer_group=layer.layer_group)
    for p in projects_by_layergroup:
        json_toc = p.project.toc_order
        try:
            toc = json.loads(json_toc)
            if layer.layer_group.name in toc:
                indexes = []
                for l in toc.get(layer.layer_group.name).get('layers'):
                    indexes.append(int(toc.get(layer.layer_group.name).get('layers').get(l).get('order')))
                
                if len(indexes) > 0:
                    order = max(indexes) + 1
                else:
                    lg_order = toc.get(layer.layer_group.name).get('order')
                    order = int(lg_order) + 1
                    
                toc.get(layer.layer_group.name).get('layers')[layer.name] = {
                    'name': layer.name,
                    'title': layer.title,
                    'order': order
                }
            p.project.toc_order = json.dumps(toc)
            p.project.save()
        except Exception:
            pass


def toc_move_layer(layer, old_layer_group): 
    projects_by_layergroup = ProjectLayerGroup.objects.filter(layer_group=old_layer_group)
    for p in projects_by_layergroup:
        json_toc = p.project.toc_order
        try:
            toc = json.loads(json_toc)
            if old_layer_group.name in toc and layer.name in toc.get(old_layer_group.name).get('layers'):
                del toc.get(old_layer_group.name).get('layers')[layer.name]
            p.project.toc_order = json.dumps(toc)
            p.project.save()
        except Exception:
            pass
        
    toc_add_layer(layer)

def toc_remove_layer(layer): 
    projects_by_layergroup = ProjectLayerGroup.objects.filter(layer_group=layer.layer_group)
    for p in projects_by_layergroup:
        json_toc = p.project.toc_order
        try:
            toc = json.loads(json_toc)
            if layer.layer_group.name in toc:
                del toc.get(layer.layer_group.name).get('layers')[layer.name]
            p.project.toc_order = json.dumps(toc)
            p.project.save()
        except Exception:
            #Si json.loads da error en el parseo no se hace nada, se pasa al siguiente e impedimos que pete y se corte la ejecucíón
            pass

def get_absolute_url(url, headers={}):
    """
    Converts a relative URL to an absolute URL. Usage examples:
    get_absolute_url('/relative/url/', request.META)
    returns 'https://myvalidorigin.com/relative/url/'

    get_absolute_url('https://absoluteurl.com/my-path/', request.META)
    returns 'https://absoluteurl.com/my-path/'
    
    The following rules are used for the conversion:
    - if the URL is absolute, it is returned with no changes
    - if the URL is relative (e.g. it does not include protocol, host name
    nor port), it is converted to an absolute URL
    - the absolute URL is build using HTTP_ORIGIN header value, provided that it
    is an origin defined in ALLOWED_HOST_NAMES setting. Otherwise, BASE_URL setting
    is used to build the absolute URL
    """
    try:
        # first check if it is an absolute url
        validate = URLValidator(schemes=['https','http'])
        validate(url)
        return url
    except Exception as e: # relative URL
        if settings.DEBUG == True: # more permissive validation to allow URLs similar to https://gvsigol-geoserver/geoserver
            try:
                parsed = urlparse(url)
                if all([parsed.scheme, parsed.netloc]):
                    return url
            except:
                pass
    base_url = settings.BASE_URL
    try:
        origin = headers.get('HTTP_ORIGIN')
        if origin and origin != base_url:
            if origin in settings.ALLOWED_HOST_NAMES:
                base_url = origin
            else:
                logger.warning("Not allowed HTTP_ORIGIN: " + origin)
    except:
        pass
    return base_url + url

def get_geoserver_base_url(request, url):
    return url
   
def get_wms_url(workspace):
    url = workspace.wms_endpoint.replace(settings.BASE_URL, '')
    return url

def get_wfs_url(workspace):
    url = workspace.wfs_endpoint.replace(settings.BASE_URL, '')
    return url

def get_wcs_url(workspace):
    url = workspace.wcs_endpoint.replace(settings.BASE_URL, '')
    return url

def get_cache_url(workspace):
    if workspace.wmts_endpoint and workspace.wmts_endpoint.__len__() > 0:
        url = workspace.wmts_endpoint.replace(settings.BASE_URL, '')
        return url
    
    url = workspace.cache_endpoint.replace(settings.BASE_URL, '')
    return url

def get_vector_tile_url(workspace, layer):
    """
    Genera la URL base para obtener vector tiles (MVT) de una capa.
    
    La URL sigue el formato TMS de GeoWebCache:
    /geoserver/gwc/service/tms/1.0.0/{workspace}:{layer}@EPSG:900913@pbf/{z}/{x}/{y}.pbf
    
    Args:
        workspace: Objeto Workspace
        layer: Objeto Layer
    
    Returns:
        URL relativa para obtener vector tiles (con placeholders {z}, {x}, {y})
    """
    # Obtener la URL base del servidor (sin el path /wms, /wfs, etc.)
    server_url = workspace.server.frontend_url.replace(settings.BASE_URL, '')
    layer_name = workspace.name + ':' + layer.name
    
    # Formato TMS para vector tiles
    # Nota: Usamos EPSG:900913 que es equivalente a EPSG:3857 y es el que usa GeoWebCache por defecto
    tms_url = "{server}/gwc/service/tms/1.0.0/{layer}@EPSG%3A900913@pbf/{{z}}/{{x}}/{{y}}.pbf".format(
        server=server_url,
        layer=layer_name.replace(':', '%3A')
    )
    return tms_url

def get_catalog_url(request, layer):   
    catalog_url = ''
    if 'gvsigol_plugin_catalog' in settings.INSTALLED_APPS:
        from gvsigol_plugin_catalog import settings as catalog_settings
        from gvsigol_plugin_catalog.models import  LayerMetadata
        
        url = catalog_settings.CATALOG_URL
        try: 
            lm = LayerMetadata.objects.get(layer=layer)
            catalog_url = get_catalog_url_from_uuid(request, lm.metadata_uuid, url)
        except Exception as e:
            pass
        
    return catalog_url

def get_catalog_url_from_uuid(request, metadata_uuid, baseUrl=None, lang=None):
    metadata_url = ''
    if metadata_uuid and 'gvsigol_plugin_catalog' in settings.INSTALLED_APPS:
        if lang is None:
            lang = get_iso_language(request).part2b
        if not baseUrl:
            from gvsigol_plugin_catalog import settings as catalog_settings
            baseUrl = catalog_settings.CATALOG_BASE_URL
        try:
            if 'username' in request.session:
                if request.session['username'] is not None and request.session['password'] is not None:
                    split_catalog_url = baseUrl.split('//')
                    baseUrl = split_catalog_url[0] + '//' + request.session['username'] + ':' + request.session['password'] + '@' + split_catalog_url[1]
            metadata_url = baseUrl + catalog_settings.CATALOG_EDITOR_PATH + '#/metadata/' + metadata_uuid
        except Exception as e:
            pass
        
    return metadata_url

def get_layer_metadata_uuid(layer):
    if 'gvsigol_plugin_catalog' in settings.INSTALLED_APPS:
        from gvsigol_plugin_catalog.models import  LayerMetadata
        
        try: 
            lm = LayerMetadata.objects.get(layer=layer)
            return lm.metadata_uuid
        except Exception as e:
            pass
    return ''

def update_layer_metadata_uuid(layer, uuid):
    if 'gvsigol_plugin_catalog' in settings.INSTALLED_APPS:
        from gvsigol_plugin_catalog.models import  LayerMetadata
        
        try: 
            lm = LayerMetadata.objects.get(layer=layer)
            if uuid != '':
                lm.metadata_uuid = uuid
                lm.save()
                return
            else:
                lm.delete()
                return
        except LayerMetadata.MultipleObjectsReturned as e:
            lm = LayerMetadata.objects.filter(layer=layer).delete()
        except LayerMetadata.DoesNotExist as e:
            pass
        if uuid != '':
            lm = LayerMetadata()
            lm.layer = layer
            lm.metadata_uuid = uuid
            lm.save()

def sendMail(user, password):
            
    subject = _('New user account')
    
    first_name = ''
    last_name = ''
    try:
        first_name = str(user.first_name, 'utf-8')
        
    except TypeError:
        first_name = user.first_name
        
    try:
        last_name = str(user.last_name, 'utf-8')
        
    except TypeError:
        last_name = user.last_name
    
    body = _('Account data') + ':\n\n'   
    body = body + '  - ' + _('Username') + ': ' + user.username + '\n'
    body = body + '  - ' + _('First name') + ': ' + first_name + '\n'
    body = body + '  - ' + _('Last name') + ': ' + last_name + '\n'
    body = body + '  - ' + _('Email') + ': ' + user.email + '\n'
    body = body + '  - ' + _('Password') + ': ' + password + '\n'
    
    toAddress = [user.email]           
    fromAddress = settings.EMAIL_HOST_USER
    send_mail(subject, body, fromAddress, toAddress, fail_silently=False)   

supported_crs = {}
supported_crs_array = []
crs_lock = Lock()

def get_supported_crs(used_crs=None):
    global supported_crs
    global supported_crs_array
    acquired = crs_lock.acquire(timeout=15)
    if acquired:
        try:
            if (not supported_crs) or used_crs:
                
                if settings.USE_DEFAULT_SUPPORTED_CRS:
                    for item in list(settings.SUPPORTED_CRS.items()):
                        supported_crs_array.append(item[1])
                    supported_crs = settings.SUPPORTED_CRS
                    return settings.SUPPORTED_CRS
                
                supported_crs = {}
                
                file_crs = genfromtxt(os.path.join(settings.BASE_DIR, 'gvsigol_core/static/crs_axis_order/mapaxisorder.csv'), skip_header=1)
                
                db = settings.DATABASES['default']
                
                dbhost = settings.DATABASES['default']['HOST']
                dbport = settings.DATABASES['default']['PORT']
                dbname = settings.DATABASES['default']['NAME']
                dbuser = settings.DATABASES['default']['USER']
                dbpassword = settings.DATABASES['default']['PASSWORD']
                
                #connection = get_connection(dbhost, dbport, dbname, dbuser, dbpassword)
                try:
                    connection = psycopg2.connect("host=" + dbhost +" port=" + dbport +" dbname=" + dbname +" user=" + dbuser +" password="+ dbpassword);
                    connection.set_isolation_level(psycopg2.extensions.ISOLATION_LEVEL_AUTOCOMMIT)
                    print("Connect ... ")
                
                except Exception as e:
                    print("Failed to connect!", e)
                    return []
                cursor = connection.cursor()
                
                try:        
                    create_schema = "SELECT * FROM public.spatial_ref_sys ORDER BY srid;"       
                    cursor.execute(create_schema)
                    rows = cursor.fetchall()
            
                except Exception as e:
                    print("SQL Error", e)
                    if not e.pgcode == '42710':
                        return supported_crs   
                finally:
                    try:
                        connection.close();
                    except:
                        pass
                        
                for row in rows:
                    s = row[4]
                    
                    unit_found = s.find('+units=')
                    unit_const = len('+units=')
                    if unit_found > -1:
                        if s[unit_found+unit_const] == 'm':
                            unit = 'meter'
                        else:
                            continue # skip unsupported unit
                    else:
                        unit = 'degree'
                    
                    
                    s2 = row[3]
                    title = s2[s2.find('[')+1:s2.find(',')]
                    title = title.replace('"', '')
                        
                    axis_order = ''
                    if row[2] in NEU_AXIS_ORDER_SRSS and row[4]:
                        axis_order = ' +axis=neu'
                    
                    if row[4]:
                        crs = {
                            'code': row[1] + ':' + str(row[2]),
                            'title': title,
                            'definition': row[4] + axis_order,
                            'units': unit+'s'
                        }
                    
                    if not used_crs:
                        supported_crs[row[0]] = crs
                        supported_crs_array.append(crs)
                    else:
                        for crs in used_crs:
                            current_crs = row[1]+':'+str(row[2])
                            if current_crs == crs['code']:
                                supported_crs[str(row[0])] = crs
                                supported_crs_array.append(crs)
            return supported_crs
        except:
            pass
        finally:
            crs_lock.release()
    # return from settings if everything fails
    return settings.SUPPORTED_CRS
   
def get_supported_crs_array(used_crs=None):  
    global supported_crs_array
    get_supported_crs(used_crs)
    return supported_crs_array
     
def get_plugins_config():
    plugins_config = {}
    for plugin in gvsigol.settings.INSTALLED_APPS:
        if 'gvsigol_app_' in plugin or 'gvsigol_plugin_' in plugin:
            try:
                plugin_settings = importlib.import_module(plugin + ".settings")
                settings_dict = {}
                for config_var in dir(plugin_settings):
                    if not config_var.startswith("__"):
                        settings_dict[config_var] = getattr(plugin_settings, config_var)
                if len(settings_dict) > 0:
                    plugins_config[plugin] = settings_dict
            except ImportError:
                pass
    return plugins_config

def set_state(conf, state):
    for conf_lg in conf['layerGroups']:
        for state_lg in state['layerGroups']:
            if conf_lg['groupName'] == state_lg['groupName']:
                conf_lg['visible'] = state_lg['visible']
                for conf_l in conf_lg['layers']:
                    for state_l in state_lg['layers']:
                        if conf_l['name'] == state_l['name']:
                            conf_l['visible'] = state_l['visible']
                            conf_l['opacity'] = state_l['opacity']
                            conf_l['order'] = state_l['order']
                            conf_l['baselayer'] = state_l['baselayer']
                            if state_l['baselayer']:
                                conf_l['default_baselayer'] = state_l['default_baselayer']
                            
    conf['view'] = {}
    conf['view'] = state['view']
                
    return conf

def get_iso_language(request, default_lang='en'):
    try:
        return languages.get(part1=request.LANGUAGE_CODE.split("-")[0])
    except:
        return languages.get(part1=default_lang)

def is_shell_process():
    try:
        if sys.argv[0].lower().endswith('manage') or sys.argv[0].lower().endswith('manage.py') and sys.argv[1] == 'shell':
            return True
    except:
        pass
    return False

def is_manage_process():
    return (sys.argv[0].lower().endswith('manage') or sys.argv[0].lower().endswith('manage.py'))

def is_manage_runserver(only_main=True):
    if is_manage_process():
        if sys.argv[1] == 'runserver':
            if only_main:
                return os.environ.get('RUN_MAIN') == 'true'
            return True
    return False

def is_manage_testserver():
    if is_manage_process():
        if sys.argv[1] == 'testserver':
            return True
    return False

def is_gvsigol_process(include_runserver=True, include_testserver=False):
    from gvsigol.celery import is_celery_process
    if not is_celery_process() and not is_manage_process():
        return True
    if include_runserver and  is_manage_runserver():
        return True
    if include_testserver and is_manage_testserver():
        return True

def get_canonical_epsg3857_extent(extent_str):
    """
    Ensures the center of the extent is within the EPSG:3857 projection bounds
    """
    try:
        epsg3857_min_x = -20037508.34
        epsg3857_max_x = 20037508.34
        epsg3857_min_y = -20037508.34
        epsg3857_max_y = 20037508.34
        
        extent = extent_str.split(",")
        min_x = float(extent[0])
        min_y = float(extent[1])
        max_x = float(extent[2])
        max_y = float(extent[3])
        
        extent_width = max_x - min_x
        center_x = min_x + extent_width / 2.0
        
        if (center_x < epsg3857_min_x):
            # we first move the extent to pure negative coordinates to ensure the module brings the center to
            # the "right" world, then we undo this movement to move the center to the right location
            center_x = (center_x + epsg3857_min_x) % (2*epsg3857_min_x) + epsg3857_min_x
        elif (center_x > epsg3857_max_x):
            center_x = (center_x + epsg3857_max_x) % (2*epsg3857_max_x) + epsg3857_max_x
        
        min_x = center_x - extent_width / 2.0
        max_x = center_x + extent_width / 2.0
        
        extent_height = max_y - min_y
        center_y = min_y + extent_height / 2.0

        if (center_y < epsg3857_min_y):
            center_y = (center_y + epsg3857_min_y) % (2*epsg3857_min_y) + epsg3857_min_y
        elif (center_y > epsg3857_max_y):
            center_y = (center_y + epsg3857_max_y) % (2*epsg3857_max_y) + epsg3857_max_y

        min_y = center_y - extent_height / 2.0
        max_y = center_y + extent_height / 2.0
        return str(min_x) + "," + str(min_y) + "," + str(max_x) + "," + str(max_y)
    except:
        logger.exception("Wrong extent")
        return extent_str

GOL_APP_SETTINGS = None
try:
    for app in settings.INSTALLED_APPS:
        if app.startswith("gvsigol_app_"):
            GOL_APP_SETTINGS = importlib.import_module(app+".settings")
            break
except:
    pass

def get_app_setting(key, default=None):
    """
    Gets the value of a variable from the gvsigol installed app or None
    if the variable does not exist.
    For instance, if the installed app is "gvsigol_app_test", then
    get_app_setting("MYVAR") gets the value of the variable
    gvsigol_app_test.settings.MYVAR
    """
    if GOL_APP_SETTINGS:
        return getattr(GOL_APP_SETTINGS, key, default)
    return default


def get_setting(key, default=None):
    """
    Gets the value of a variable from the gvsigol installed app, or from
    the gvsigol/settings.py if the variable is not defined by the app
    or None otherwise.
    For instance, if the installed app is "gvsigol_app_test", then
    get_setting("MYVAR") tries to get the value of the variable
    gvsigol_app_test.settings.MYVAR. If it is not found, it tries to
    get the value of gvsigol.settings.MYVAR. It will return None if
    the variable is not defined on those settings.py files.
    """
    return get_app_setting(key, getattr(settings, key, default))

def get_user_projects(request, permissions=ProjectRole.PERM_READ):
    public_projects = Project.objects.filter(is_public=True)
    if request.user and request.user.is_authenticated:
        if request.user.is_superuser:
            return Project.objects.all()
        roles = auth_backend.get_roles(request)
        user_created_projects = Project.objects.filter(created_by=request.user.username)
        if isinstance(permissions, list):
            allowed_projects = Project.objects.filter(projectrole__role__in=roles, projectrole__permission__in=permissions)
        else:
            allowed_projects = Project.objects.filter(projectrole__role__in=roles, projectrole__permission=permissions)
        projects = public_projects | user_created_projects | allowed_projects
        return projects.distinct()
    else:
        return public_projects


def _sort_key_no_accents(s):
    if not s:
        return ''
    nfd = unicodedata.normalize('NFD', (s or '').lower())
    return ''.join(c for c in nfd if unicodedata.category(c) != 'Mn')


def get_public_items_ordered(mobile=False):
    """Public projects and applications for landing grids, respecting global UserHomeOrder.

    With mobile=True, project urls point to the mobile viewer (mobile_url).
    """
    hidden_prefix = getattr(settings, 'UI_HIDEN_PROJECTS_PREFIX', '')
    # listed=False: público por enlace, pero fuera de las páginas públicas
    query = (
        Project.objects.filter(is_public=True, listed=True, expiration_date__gte=datetime.datetime.now()) |
        Project.objects.filter(is_public=True, listed=True, expiration_date=None)
    )
    if hidden_prefix:
        query = query.exclude(name__startswith=hidden_prefix)
    public_projects = []
    for p in query.order_by('title'):
        public_projects.append({
            'id': p.id,
            'title': p.title,
            'description': p.description or '',
            'image': unquote(p.image_url),
            'url': p.mobile_url if mobile else p.url,
            'item_type': 'public',
        })

    apps_query = Application.objects.filter(is_public=True, listed=True)
    if hidden_prefix:
        apps_query = apps_query.exclude(name__startswith=hidden_prefix)
    public_apps = []
    for app in apps_query.order_by('title'):
        public_apps.append({
            'id': app.id,
            'title': app.title or app.name,
            'description': app.description or '',
            'image': app.image_url,
            'url': app.absurl,
            'item_type': 'app',
        })

    all_items = sorted(public_projects + public_apps, key=lambda x: _sort_key_no_accents(x.get('title') or ''))

    global_order = UserHomeOrder.objects.filter(user__isnull=True).first()
    if global_order and global_order.order_type == UserHomeOrder.ORDER_MANUAL and global_order.order_data:
        try:
            order_list = json.loads(global_order.order_data)
            lookup = {}
            for item in all_items:
                lookup[(item['item_type'], item['id'])] = item
            seen = set()
            ordered = []
            for entry in order_list:
                key = (entry.get('type'), entry['id'])
                if key in lookup and key not in seen:
                    ordered.append(lookup[key])
                    seen.add(key)
            ordered += [item for item in all_items if (item['item_type'], item['id']) not in seen]
            all_items = ordered
        except Exception:
            pass

    return all_items


def _viewer_is_spa(project):
    preferred = project.viewer_preferred_ui or getattr(settings, 'FALLBACK_VIEWER_UI', '')
    return preferred == Project.REACT_SPA_UI


def get_public_layer_catalog():
    """Public layers an anonymous user can open, one entry per layer.

    A layer is listed when it is public and its group is linked to at least
    one non-expired public project shown on the public pages (listed) as a
    non-base group. Each entry carries
    the viewers that include it.
    """
    now = datetime.datetime.now()
    hidden_prefix = getattr(settings, 'UI_HIDEN_PROJECTS_PREFIX', '')
    projects = (
        Project.objects.filter(is_public=True, listed=True, expiration_date__gte=now) |
        Project.objects.filter(is_public=True, listed=True, expiration_date=None)
    )
    if hidden_prefix:
        projects = projects.exclude(name__startswith=hidden_prefix)
    project_ids = list(projects.values_list('id', flat=True))
    if not project_ids:
        return []

    links = (
        ProjectLayerGroup.objects.filter(project_id__in=project_ids, baselayer_group=False)
        .select_related('project', 'layer_group')
    )
    viewers_by_group = {}
    for link in links:
        bucket = viewers_by_group.setdefault(link.layer_group_id, {})
        if link.project_id in bucket:
            continue
        project = link.project
        bucket[link.project_id] = {
            'id': project.id,
            'title': project.title or project.name,
            'url': project.url,
            'spa': _viewer_is_spa(project),
        }
    if not viewers_by_group:
        return []

    layers = (
        Layer.objects.filter(public=True, layer_group_id__in=list(viewers_by_group.keys()))
        .select_related('layer_group')
    )
    items = []
    for layer in layers:
        viewers = list(viewers_by_group.get(layer.layer_group_id, {}).values())
        if not viewers:
            continue
        viewers.sort(key=lambda viewer: _sort_key_no_accents(viewer.get('title') or ''))
        group = layer.layer_group
        items.append({
            'id': layer.id,
            'title': layer.title or layer.name,
            'group': (group.title or group.name) if group else '',
            'thumbnail': layer.thumbnail_relurl,
            'viewers': viewers,
        })
    items.sort(key=lambda item: _sort_key_no_accents(item.get('title') or ''))
    return items


def get_user_applications(request):
    # Igual que get_user_projects: el superusuario ve todas
    if request.user and request.user.is_authenticated and request.user.is_superuser:
        return Application.objects.all()
    roles = auth_backend.get_roles(request)
    applications = Application.objects.filter(applicationrole__role__in=roles) \
            | Application.objects.filter(is_public=True)
    #if request.user and request.user.is_authenticated:
    #    applications = applications \
    #        | Application.objects.filter(created_by=request.user.username)
    return applications.distinct()

def get_core_tools(enabled=True):
    # force_str so titles/descriptions are plain str (safe for json.dumps / Project.tools)
    return [{
        'name': 'gvsigol_tool_navigationhistory',
        'checked': enabled,
        'title': force_str(_('Navigation history')),
        'description': force_str(_('Browse the view forward and backward'))
    },{
        'name': 'gvsigol_tool_zoom',
        'checked': enabled,
        'title': force_str(_('Zoom tools')),
        'description': force_str(_('Zoom in, zoom out, ...'))
    }, {
        'name': 'gvsigol_tool_info',
        'checked': enabled,
        'title': force_str(_('Feature info')),
        'description': force_str(_('Map information at point'))
    }, {
        'name': 'gvsigol_tool_measure',
        'checked': enabled,
        'title': force_str(_('Measure tools')),
        'description': force_str(_('It allows to measure areas and distances'))
    }, {
        'name': 'gvsigol_tool_coordinate',
        'checked': enabled,
        'title': force_str(_('Search coordinates')),
        'description': force_str(_('Center the map at given coordinates'))
    }, {
        'name': 'gvsigol_tool_coordinatecalc',
        'checked': enabled,
        'title': force_str(_('Coordinate calculator')),
        'description': force_str(_('Transform coordinates between different systems'))
    }, {
        'name': 'gvsigol_tool_location',
        'checked': enabled,
        'title': force_str(_('Geolocation')),
        'description': force_str(_('Center the map in the current position'))
    }, {
        'name': 'gvsigol_tool_shareview',
        'checked': enabled,
        'title': force_str(_('Share view')),
        'description': force_str(_('Allows you to share the view in its current state'))
    }, {
        'name': 'gvsigol_tool_selectfeature',
        'checked': enabled,
        'title': force_str(_('Select feature')),
        'description': force_str(_('Select features from current layers'))
    }]

def _hidden_project_tool_settings():
    return set(getattr(settings, 'HIDDEN_PROJECT_TOOLS', None) or [])

def is_project_tool(app_config):
    """
    Indica si un plugin se ofrece en la pestaña «Herramientas» del proyecto.
    Se ocultan los de settings.HIDDEN_PROJECT_TOOLS y los que declaran
    project_tool = False en su AppConfig (APIs, autenticación, procesos...).
    """
    if app_config.name in _hidden_project_tool_settings():
        return False
    return getattr(app_config, 'project_tool', True) is not False

def get_hidden_plugin_names():
    """Plugins instalados que no se ofrecen en el proyecto: se consideran siempre activos."""
    return [app.name for app in apps.apps.get_app_configs()
            if 'gvsigol_plugin_' in app.name and not is_project_tool(app)]

def _plugin_tool_title(app):
    """Título legible: verbose_name del plugin o, si no lo declara, su nombre sin prefijo."""
    verbose_name = force_str(app.verbose_name) if app.verbose_name else ''
    if not verbose_name or verbose_name == app.label.title():
        name = app.name.replace('gvsigol_plugin_', '').replace('_', ' ').strip()
        return name[:1].upper() + name[1:]
    # «Plugin Dashboard» → «Dashboard» (no toca «Plugin de la ...» ni «Plugin for ...»)
    return re.sub(r'^Plugin\s+(?=[A-Z])', '', verbose_name)

def get_plugin_tools(enabled=False):
    project_tools = []
    for app in apps.apps.get_app_configs():
        if 'gvsigol_plugin_' in app.name and is_project_tool(app):
            # AppConfig.verbose_name is often gettext_lazy (__proxy__), not JSON-serializable
            project_tools.append({
                'name': app.name,
                'checked': enabled,
                'title': _plugin_tool_title(app),
                'description': app.name,
            })
    project_tools.sort(key=lambda t: t['title'].casefold())
    return project_tools

def normalize_project_tools(tools):
    """
    Devuelve una copia de la lista de herramientas de un proyecto en la que los plugins
    ocultos instalados figuran siempre como activos (se añaden si faltan). Así los
    formularios, que ya no los muestran, no pueden desactivarlos al guardar.
    """
    hidden = get_hidden_plugin_names()
    result = []
    seen = set()
    for tool in tools or []:
        if isinstance(tool, dict):
            name = tool.get('name')
            if name in hidden:
                tool = dict(tool, checked=True)
            seen.add(name)
        result.append(tool)
    for name in hidden:
        if name not in seen:
            result.append({'name': name, 'checked': True, 'title': name, 'description': name})
    return result

def normalize_project_tools_json(raw):
    """normalize_project_tools sobre el JSON de Project.tools; si no es una lista, lo deja igual."""
    try:
        tools = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return raw
    if not isinstance(tools, list):
        return raw
    return json.dumps(normalize_project_tools(tools))

def get_project_tool_names(project):
    """
    Nombres de las herramientas y plugins activos del proyecto, incluidos los ocultos.
    Un proyecto sin herramientas guardadas (proyectos antiguos) tiene activas todas las del
    core y ningún plugin visible, como en el visor clásico y en get_enabled_plugins.
    """
    if not project.tools:
        return [t['name'] for t in normalize_project_tools(get_core_tools(True)) if t.get('checked')]
    try:
        tools = json.loads(project.tools)
    except (TypeError, ValueError):
        tools = []
    if not isinstance(tools, list):
        tools = []
    return [t['name'] for t in normalize_project_tools(tools)
            if isinstance(t, dict) and t.get('checked') and t.get('name')]

# Pestañas del panel lateral del visor que se pueden ocultar por proyecto (Project.hidden_drawer_tabs).
# Las claves son las que entiende la SPA; las de los plugins dependen de que el plugin esté activo.
DRAWER_TABS = ('layers', 'legend', 'details', 'markers')

def parse_hidden_drawer_tabs(raw):
    """
    Lista de pestañas ocultas, en el orden de DRAWER_TABS, a partir del JSON guardado (o de una
    lista, p. ej. de un paquete de proyecto). Vacío, inválido o claves desconocidas = se ignoran.
    """
    if not raw:
        return []
    tabs = raw
    if isinstance(raw, str):
        try:
            tabs = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(tabs, list):
        return []
    return [t for t in DRAWER_TABS if t in tabs]

def normalize_hidden_drawer_tabs_json(raw):
    """JSON normalizado para Project.hidden_drawer_tabs, o None si se ven todas."""
    tabs = parse_hidden_drawer_tabs(raw)
    return json.dumps(tabs) if tabs else None

def listed_from_post(post, is_public, current=True):
    """Valor de «Mostrar en las páginas públicas» (Project/Application.listed) desde un formulario.

    El interruptor solo se envía activo si el recurso es público, y va acompañado de
    'listed_present' (una casilla desmarcada no se envía). Si el recurso no es público, o el
    formulario no trae el interruptor (usuario sin pestaña de permisos), se conserva el valor
    actual: al volver a hacerlo público recupera lo que tenía.
    """
    if not is_public or 'listed_present' not in post:
        return current
    return 'listed' in post

def get_hidden_drawer_tabs(project):
    """Pestañas ocultas del proyecto, en el orden de DRAWER_TABS. Vacío o inválido = todas visibles."""
    return parse_hidden_drawer_tabs(getattr(project, 'hidden_drawer_tabs', None))

def hidden_drawer_tabs_from_post(post):
    """
    JSON de las pestañas ocultas a partir de los interruptores drawer_tab_<clave> del formulario,
    o None si se ven todas (así los proyectos sin tocar no guardan nada).
    """
    hidden = [t for t in DRAWER_TABS if ('drawer_tab_' + t) not in post]
    return json.dumps(hidden) if hidden else None

def get_available_tools(core_enabled=True, plugin_enabled=True):
    """
    Gets the definition of available tools
    (core tools plus plugin tools)

    Parameters:
    :param core_enabled: Whether the core tools should enabled. Defaults to True
    :param plugin_enabled: Whether the plugin tools should enabled. Defaults to False
    """
    return get_core_tools(core_enabled) + get_plugin_tools(plugin_enabled)

def get_enabled_plugins(project):
    """
    Gets the list of plugins enabled for the provided project.
    """
    project_tools = json.loads(project.tools) if project.tools else get_plugin_tools(False)
    project_tools = normalize_project_tools(project_tools)
    return [ p['name'] for p in project_tools if p.get('checked') and p.get('name', '').startswith('gvsigol_plugin_')]
