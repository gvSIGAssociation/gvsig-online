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
@author: Jose Badia <jbadia@scolab.es>
'''

from django.shortcuts import render, redirect
from django.http import HttpResponseRedirect, HttpResponseBadRequest, HttpResponseNotFound, HttpResponse, JsonResponse
from .geocoder import Geocoder
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_http_methods, require_safe,require_POST, require_GET
from gvsigol_plugin_geocoding.models import DATASTORE_TYPES, OBSOLETE_TYPES, Provider
from django.utils.translation import gettext as _
from gvsigol_auth.utils import superuser_required, staff_required
from .access import allowed_provider_ids, provider_id_from_token, sign_suggestions
from .forms_services import ProviderForm, ProviderUpdateForm
from .geocoder_postgres import datastore_params
from .postgres_index import create_search_index, search_status
from gvsigol_plugin_geocoding.utils import *
from gvsigol_plugin_geocoding import settings as geocoding_setting
from gvsigol import settings as core_settings
import json
import ast
import math
from gvsigol_services.models import Workspace, Datastore
from gvsigol_services.views import backend_resource_list_available,\
    backend_resource_list
from gvsigol_services.backend_postgis import Introspect
from django.views.decorators.csrf import csrf_exempt
from django.contrib import messages
from gvsigol_core.models import Project

from time import time
import logging
logger = logging.getLogger("gvsigol")


# (configuración de los proveedores, geocodificador creado con ella): ver get_geocoder
_cached_geocoder = (None, None)

@login_required()
@staff_required
def provider_list(request):
    # Los proveedores sin almacén de datos se muestran marcados (Provider.is_broken): consultar
    # el listado no borra nada
    providers = Provider.objects.none()
    if request.user.is_superuser:
        providers = Provider.objects.order_by('order')
    
    response = {
        'providers': providers
    }
    return render(request, 'provider_list.html', response)



@login_required()
@superuser_required
def provider_add(request):        
    if request.method == 'POST':
        form = ProviderForm(request.POST, request.FILES)
        has_errors = False
        try:
            newProvider = Provider()

            type = request.POST.get('type')
            newProvider.type = type
            if type in OBSOLETE_TYPES:
                form.add_error(None, _('This type of provider depends on Solr and can no longer be added'))
                has_errors = True
            newProvider.category = request.POST.get('category')
            
            params = {}
            
            if type == 'generic':
                if 'params' in request.POST:
                    candidates = request.POST.get('candidates_url')
                    find = request.POST.get('find_url')
                    reverse = request.POST.get('reverse_url')
                    try:
                        limit = int(request.POST.get('max_results'))
                    except:
                        limit = 10
                    params = {
                        'candidates_url': candidates,
                        'find_url': find,
                        'reverse_url': reverse,
                        'max_results': limit,
                        'filter' : ''
                    }

            elif type=='cartociudad' or type=='user' or type=='postgres':
                if 'params' in request.POST:
                    params = json.loads(request.POST.get('params'))
                workspace = request.POST.get('workspace')
                datastore = request.POST.get('datastore')

                ws = Workspace.objects.get(id=workspace)
                ds = Datastore.objects.filter(workspace=ws, name=datastore).first()

                if type=='user' or type=='postgres':
                    resource = request.POST.get('resource')
                    id_field = request.POST.get('id_field')
                    text_field = request.POST.get('text_field')
                    geom_field = request.POST.get('geom_field')

                    params = {
                        'datastore_id': ds.id,
                        'resource': str(resource),
                        'id_field': str(id_field),
                        'text_field': str(text_field),
                        'geom_field': str(geom_field)
                    }
                
                if type=='cartociudad':
                    resources_needed = isValidCartociudadDB(ds)

                    if resources_needed.__len__() > 0:
                        form.add_error(None, _("Error: DataStore has not a valid CartoCiudad schema (Needed " + ', '.join(resources_needed) + ")"))
                        has_errors = True
                    params = {
                        'datastore_id': ds.id,
                    } 
            else: 
                if 'params' in request.POST:
                    params = ast.literal_eval(request.POST.get('params'))
                            
            if type != 'user' and type!='postgres':
                prov = Provider.objects.filter(type=type)
                if prov and prov.__len__() > 0:
                    form.add_error(None, _("Error: this type of provider is already added to the project"))
                    has_errors = True
                if type == 'googlemaps':
                    if not 'key' in params or params['key'] == '':
                        form.add_error(None, _("Error: API-Key is needed"))
                        has_errors = True
            
            if not has_errors:       
                newProvider.params = json.dumps(params)
                    
            
                newProvider.order = Provider.objects.all().count()+1
                if request.FILES.get('image'):
                    newProvider.image = request.FILES.get('image')  

                newProvider.save()  

                project_mode = request.POST.get('project_mode')
                if project_mode == 'all':
                    newProvider.projects.set(Project.objects.all())
                else:
                    selected_projects = request.POST.getlist('projects')
                    if selected_projects and len(selected_projects) > 0:
                        selected_projects = list(dict.fromkeys(selected_projects))
                        newProvider.projects.set(selected_projects)
                
                if newProvider.type == 'nominatim' or newProvider.type == 'googlemaps' or newProvider.type == 'icv' or newProvider.type == 'new_cartociudad':
                    return redirect('provider_list')

                return redirect('provider_update', provider_id=newProvider.pk)
            
        except Exception as e:
            logger.exception(str(e))
            form.add_error(None, str(e))

    else:
        form = ProviderForm()
        providers = None
        if request.user.is_superuser:
            providers = Provider.objects.all()
            if request.user.is_superuser:
                form.fields['workspace'].queryset = Workspace.objects.all().order_by('name')
            else:
                form.fields['workspace'].queryset = Workspace.objects.filter(created_by__exact=request.user.username).order_by('name')
            
            
    return render(request,'provider_add.html',{'form': form, 'settings': json.dumps(geocoding_setting.GEOCODING_PROVIDER) })


def isValidCartociudadDB(datastore):
    params = json.loads(datastore.connection_params)
    host = params['host']
    port = params['port']
    dbname = params['database']
    user = params['user']
    passwd = params['passwd']
    schema = params.get('schema', 'public')
    i = Introspect(database=dbname, host=host, port=port, user=user, password=passwd)
    resources = i.get_tables(schema)
    i.close()
    
    resources_needed = []
    
    #if not geocoding_setting.CARTOCIUDAD_DB_CODIGO_POSTAL in resources:
    #    resources_needed.append(geocoding_setting.CARTOCIUDAD_DB_CODIGO_POSTAL)
    
    if not resources or not geocoding_setting.CARTOCIUDAD_DB_TRAMO_VIAL in resources:
        resources_needed.append(geocoding_setting.CARTOCIUDAD_DB_TRAMO_VIAL)
        
    if not resources or not geocoding_setting.CARTOCIUDAD_DB_PORTAL_PK in resources:
        resources_needed.append(geocoding_setting.CARTOCIUDAD_DB_PORTAL_PK)
        
    #if not geocoding_setting.CARTOCIUDAD_DB_MANZANA in resources:
    #    resources_needed.append(geocoding_setting.CARTOCIUDAD_DB_MANZANA)
        
    #if not geocoding_setting.CARTOCIUDAD_DB_LINEA_AUXILIAR in resources:
    #    resources_needed.append(geocoding_setting.CARTOCIUDAD_DB_LINEA_AUXILIAR)
        
    if not resources or  not geocoding_setting.CARTOCIUDAD_DB_MUNICIPIO_VIAL in resources:
        resources_needed.append(geocoding_setting.CARTOCIUDAD_DB_MUNICIPIO_VIAL)
        
    if not resources or  not geocoding_setting.CARTOCIUDAD_DB_MUNICIPIO in resources:
        resources_needed.append(geocoding_setting.CARTOCIUDAD_DB_MUNICIPIO)
        
    if not resources or  not geocoding_setting.CARTOCIUDAD_DB_PROVINCIA in resources:
        resources_needed.append(geocoding_setting.CARTOCIUDAD_DB_PROVINCIA)
        
    #if not geocoding_setting.CARTOCIUDAD_DB_TOPONIMO in resources:
    #    resources_needed.append(geocoding_setting.CARTOCIUDAD_DB_TOPONIMO)

    return resources_needed


@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@superuser_required
def provider_update(request, provider_id):
    provider = Provider.objects.get(id=provider_id)
    workspace_id = ''
    workspace = ''
    datastore = ''
    resource = ''
    
    if provider==None:
        return HttpResponseNotFound(_('Provider not found'))

    if provider.is_broken:
        messages.error(request, _('The data store of this provider no longer exists. Delete the provider and create it again.'))
        return redirect('provider_list')

    if request.method == 'POST':
        form = ProviderUpdateForm(request.POST)
        
        type = request.POST.get('provider-type')
        if type!='cartociudad' and type!='user' and type != 'postgres':
            provider.category = request.POST['category']
        if request.FILES.get('image'):
            provider.image = request.FILES.get('image')  
        
        params = {}
        if 'params' in request.POST:
            params = ast.literal_eval(request.POST.get('params'))
        has_errors = False
        
        if type=='generic':
            candidates = request.POST.get('candidates_url')
            find = request.POST.get('find_url')
            reverse = request.POST.get('reverse_url')
            try:
                limit = int(request.POST.get('max_results'))
            except:
                limit = 10
            params = {
                'candidates_url': candidates,
                'find_url': find,
                'reverse_url': reverse,
                'max_results': limit,
                'filter' : ''
            }

        if type=='cartociudad' or type=='user' or type=='postgres':
            workspace = request.POST.get('provider-workspace')
            datastore = request.POST.get('provider-datastore')

            ws = Workspace.objects.filter(name=workspace).first()
            ds = Datastore.objects.filter(workspace=ws, name=datastore).first()

            if type=='user':
                resource = request.POST.get('provider-resource')
                id_field = request.POST.get('provider-id_field')
                text_field = request.POST.get('provider-text_field')
                geom_field = request.POST.get('provider-geom_field')

                params = {
                    'datastore_id': ds.id,
                    'resource': str(resource),
                    'id_field': str(id_field),
                    'text_field': str(text_field),
                    'geom_field': str(geom_field)
                }
            
            if type=='cartociudad':
                resources_needed = isValidCartociudadDB(ds)

                if resources_needed.__len__() > 0:
                    form.add_error(None, _("Error: DataStore has not a valid CartoCiudad schema (Needed " + ', '.join(resources_needed) + ")"))
                    has_errors = True
                params = {
                    'datastore_id': ds.id,
                }
            if type=='postgres':
                try:
                    searchable, indexed = search_status(provider)
                except Exception:
                    logger.exception('geocoding: no se puede consultar el almacén del proveedor %s', provider.pk)
                    messages.error(request, _('Could not connect to the data store'))
                    has_errors = True
                else:
                    if not searchable:
                        messages.error(request, _('The search index has not been created yet. Create it before saving.'))
                        has_errors = True
            
        if type == 'googlemaps':
            if not 'key' in params or params['key'] == '':
                form.add_error(None, _("Error: API-Key is needed"))
                has_errors = True 
                
        if not has_errors:       
            provider.params = json.dumps(params)
                
            provider.save()

            project_mode = request.POST.get('project_mode')
            if project_mode == 'all':
                provider.projects.set(Project.objects.all())
            else:
                selected_projects = request.POST.getlist('projects')
                if selected_projects and len(selected_projects) > 0:
                    selected_projects = list(dict.fromkeys(selected_projects))
                    provider.projects.set(selected_projects)

            return redirect('provider_list')
    else:
        form = ProviderUpdateForm(instance=provider)
        params = json.loads(provider.params)
        form.fields['category'].initial = provider.category

        if provider.type == 'generic':
            form.fields['candidates_url'].initial = params["candidates_url"]
            form.fields['find_url'].initial = params["find_url"]
            form.fields['reverse_url'].initial = params["reverse_url"]
            form.fields['max_results'].initial = params["max_results"]
        
        if provider.type == 'user' or provider.type == 'cartociudad' or provider.type == 'postgres':
            datastore_id = params["datastore_id"]
            datastore = Datastore.objects.get(id=datastore_id)
            
            form.fields['workspace'].initial = datastore.workspace.name
            form.fields['datastore'].initial = datastore.name
            if provider.type == 'user' or provider.type == 'postgres':
                form.fields['resource'].initial = params["resource"]
                form.fields['id_field'].initial = params["id_field"]
                form.fields['text_field'].initial = params["text_field"]
                form.fields['geom_field'].initial = params["geom_field"]
            
            if params and 'datastore_id' in params:
                ds = Datastore.objects.get(id=params['datastore_id'])
                workspace_id = ds.workspace.id
                workspace = ds.workspace.name
                datastore = ds.name
            if params and 'resource' in params:
                resource = params['resource']
            
        form.fields['params'].initial = provider.params
    
    image_url = os.path.join(core_settings.BASE_URL + core_settings.STATIC_URL, 'img/geocoding/toponimo.png');
    #image_url = '../static/img/geocoding/toponimo.png'
    if provider.image:
        image_url = provider.image.url
        # HACK HTTPS
        image_url = image_url.replace("https", "http")
    
    
        
    context = {
        'form': form, 
        'params': provider.params, 
        'type': provider.type, 
        'provider_id': provider_id, 
        'image_photo_url': image_url,
        'workspace_id' : workspace_id,
        'workspace_name' : workspace,
        'datastore' : datastore,
        'resource' : resource,
        'provider_projects': json.dumps(list(provider.projects.values('id', 'name', 'description'))),
        'all_projects': json.dumps(list(Project.objects.values('id', 'name', 'description')))
    }
        
    return render(request, 'provider_update.html', context)


@login_required()
@require_http_methods(["GET", "POST", "HEAD"])
@superuser_required
def provider_update_order(request, provider_id, order):
    provider = Provider.objects.get(id=provider_id)
    if provider!=None and request.method == 'POST':
        provider.order = order
        provider.save()
        return HttpResponse(status=200)
        
    return HttpResponse(status=500)
 
@login_required()
@require_POST
@superuser_required
def provider_delete(request, provider_id):
    try:
        provider = Provider.objects.get(pk=provider_id)
        if delete_XML_config(provider):
            remove_solr_data(provider)
            remove_solr_config(provider)
            reload_solr_config()
        provider.delete()
    except Exception as e:
        return HttpResponse('Error deleting provider: ' + str(e), status=500)
    
    return redirect('provider_list')

@login_required()
@require_POST
@superuser_required
def provider_full_import(request, provider_id):
    provider = Provider.objects.get(pk=provider_id)
    if provider.type == 'postgres':
        try:
            create_search_index(provider)
        except Exception as e:
            logger.exception('geocoding: no se puede crear el índice del proveedor %s', provider.pk)
            return HttpResponse(_('Could not create the search index: %(error)s') % {'error': e},
                                status=500, content_type='text/plain; charset=utf-8')
        return HttpResponse(status=204)

    has_config = False
    correct_conf = configure_datastore(provider)
    if provider.type == 'cartociudad':
        has_config = create_cartociudad_config(provider, correct_conf)
    has_config = create_XML_config(provider, correct_conf)
    if has_config and provider.type == 'user':
        add_solr_config(provider)
        reload_solr_config()
    remove_solr_data(provider)
    full_import_solr_data(provider)
    return redirect('provider_list')

@login_required()
@superuser_required
def provider_import_status(request, provider_id):
    provider = Provider.objects.get(pk=provider_id)
    if provider.type == 'postgres':
        # Estados que entiende provider_update.html: none, complete y error
        try:
            searchable, indexed = search_status(provider)
            status = {'status': 'none'}
            if indexed:
                status = {'status': 'complete', 'statusMessages': {'': _('Search index ready')}}
        except Exception:
            logger.exception('geocoding: no se puede consultar el almacén del proveedor %s', provider.pk)
            status = {'status': 'error', 'responseText': _('Could not connect to the data store')}
        return JsonResponse(status)

    response = status_solr_import(provider)
    
    return HttpResponse(json.dumps(response, indent=4), content_type='application/json')
    

@login_required()
@require_POST
@superuser_required
def provider_delta_import(request, provider_id):
    provider = Provider.objects.get(pk=provider_id)
    if create_XML_config(provider):
        add_solr_config(provider)
        reload_solr_config()
    delta_import_solr_data(provider)
    return redirect('provider_list')


@csrf_exempt
def get_conf(request):
    if request.method == 'POST': 
        provider = Provider.objects.all()
        has_providers = provider.__len__() > 0
        response = {
            'has_providers': has_providers, 
        }
        return HttpResponse(json.dumps(response, indent=4), content_type='folder/json')           


@login_required()
@superuser_required
def upload_shp_cartociudad(request, provider_id):
    provider = Provider.objects.get(pk=provider_id)
    create_cartociudad_config(provider)
     
    return HttpResponse('OK ', status=200)

@login_required()
@superuser_required
def upload_shp_cartociudad_status(request):
    status = {}
    # if request.method == 'GET':
    #    status = get_cartociudad_status()
            
    return HttpResponse(json.dumps(status, indent=4), content_type='application/json')
    

def find_first_candidate(request):
    suggestion = {}
    if request.method == 'GET':
        query = request.GET.get('q')  
        geocoder = get_geocoder().subset(allowed_provider_ids(request))
        results = geocoder.search_candidates(query)
        
        if results['suggestions'].__len__() > 0:
            address = json.dumps(results['suggestions'][0], indent=4)
            suggestion = geocoder.find_candidate(address)
            
    return HttpResponse(json.dumps(suggestion, indent=4), content_type='application/json')

    
@require_http_methods(["GET"])
def search_candidates(request):
    try:
        t1 = time()  
        q = request.GET.get('q', '')
        # limit = request.GET.get('limit', 10)
        providers = request.GET.get('providers', '').split(',')
        allowed = allowed_provider_ids(request)
        
        types = [p for p in providers if p] or None
        result = get_geocoder().subset(allowed, types).search_candidates(q)

        suggestions = sign_suggestions(result.get('suggestions', []))

        t2 = time()  # Tiempo después de obtener todas las sugerencias
        response = JsonResponse({
            'suggestions': suggestions
        })
        t3 = time()  # Tiempo después de crear la respuesta JSON

        logger.debug('Tsuggestions: %.2f msecs, Tjson= %.2f msecs', 
                    (t2-t1)*1000, (t3-t2)*1000)
        
        return response
    except Exception as e:
        logger.error("Error in search_candidates: %s", str(e))
        return JsonResponse({
            'error': str(e)
        }, status=500)
    
@csrf_exempt
def find_candidate(request):
    suggestion = {}
    if request.method == 'POST':
        address = json.dumps(request.POST)
        # La firma que acompaña a la sugerencia vale aunque el cliente no envíe aquí su sesión o token
        signed_id = provider_id_from_token(request.POST.get('address[token]'), request.POST.get('address[address]'))
        allowed = {signed_id} if signed_id else allowed_provider_ids(request)
        suggestion = get_geocoder().subset(allowed).find_candidate(address)
            
    return HttpResponse(json.dumps(suggestion, indent=4), content_type='application/json')

@csrf_exempt
def get_location_address(request):
    if request.method == 'POST':
        coord = request.POST.get('coord')
        type = request.POST.get('type')
        temas = request.POST.get('temas') or None
        if not is_valid_coord(coord):
            return JsonResponse({'error': 'Invalid coordinates'}, status=400)
        geocoder = get_geocoder().subset(allowed_provider_ids(request))
        location = geocoder.get_location_address(str(coord), type, temas=temas)
        
        return HttpResponse(json.dumps(location, indent=4), content_type='application/json')


def is_valid_coord(coord):
    """«lon,lat» con dos números finitos."""
    try:
        lon, lat = str(coord).split(',')[:2]
        return math.isfinite(float(lon)) and math.isfinite(float(lat))
    except ValueError:
        return False


def add_provider_safely(geocoder, provider):
    """Un proveedor mal configurado no deja sin servicio a los demás."""
    try:
        geocoder.add_provider(provider)
    except Exception:
        logger.exception('geocoding: no se puede cargar el proveedor %s (%s)', provider.pk, provider.type)


def _providers_config():
    """Todo lo que, si cambia, obliga a crear de nuevo el geocodificador."""
    providers = list(Provider.objects.filter(is_active=True).order_by('order', 'id').values_list(
        'id', 'type', 'category', 'params', 'image', 'order'))
    datastores = set()
    for _id, type, _category, params, _image, _order in providers:
        if type in DATASTORE_TYPES:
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
            add_provider_safely(geocoder, provider)
        _cached_geocoder = (config, geocoder)
    return geocoder

@csrf_exempt
def get_providers_activated(request):
    providers = Provider.objects.filter(is_active=True)
    types = []
    for provider in providers:
        types.append(provider.type)
       
    return HttpResponse(json.dumps({'types': list(set(types))}, indent=4), content_type='application/json')
    
@csrf_exempt
def get_providers_activated_by_project(request, project_id):
    providers = Provider.objects.filter(is_active=True, projects__id=project_id)        
    types = []
    for provider in providers:
        types.append(provider.type)
       
    return HttpResponse(json.dumps({'types': list(set(types))}, indent=4), content_type='application/json')
   
    

@login_required()
@superuser_required
def get_geocoding_resource_list_available(request):
    """
    Lists the resources existing on a data store, retrieving the information
    directly from the backend (which may differ from resurces available on
    Django DB). Useful to register new resources on Django DB. 
    """
    if 'name_datastore' in request.GET and 'id_workspace' in request.GET:
        id_ws = request.GET['id_workspace']
        ds_name = request.GET['name_datastore']
        ws = Workspace.objects.get(id=id_ws)
        ds_list = Datastore.objects.filter(workspace=ws,name=ds_name)
        if ds_list.__len__() > 0:
            ds = ds_list.first()
            #return redirect('backend_resource_list_available', {'id_datastore': ds.id})
            return HttpResponse(json.dumps({'id_datastore': ds.id}, indent=4), content_type='application/json')
        
    return HttpResponseBadRequest()



