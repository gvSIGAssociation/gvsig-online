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

from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponse, HttpResponseForbidden
from django.db.models import Q
from gvsigol_services import geographic_servers
from gvsigol_core import ai_assist
from gvsigol_services.models import Workspace, Datastore, Layer, Server
from gvsigol_services import utils as service_utils
from gvsigol_services.tasks import do_layer_cache_clear
from gvsigol_services.utils import paginate
from django.contrib.auth.decorators import login_required
from django.utils.translation import gettext as _
from .models import Style, StyleLayer, Rule, Library, LibraryRule, Symbolizer, ColorMap, ColorMapEntry, RasterSymbolizer, ColorRamp, ColorRampFolder, ColorRampLibrary
from gvsigol_auth import auth_backend
from gvsigol_auth.utils import staff_required
from gvsigol_symbology import services, services_library, services_unique_symbol,\
    services_unique_values, services_intervals, services_expressions, services_color_table, services_clustered_points, services_custom, services_map_heat
from django.views.decorators.csrf import csrf_exempt
from . import utils
import json
import ast
import html
from gvsigol_services.backend_postgis import Introspect
import re
import logging
from functools import wraps
from django.views.decorators.http import require_POST, require_GET
from . import geoserver_proxy, symbol_preview
logger = logging.getLogger("gvsigol")


def _forbidden(request):
    if request.method == 'POST' or request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return HttpResponseForbidden(json.dumps({'success': False, 'message': _('Not allowed')}),
                                     content_type='application/json')
    return render(request, 'illegal_operation.html', {}, status=403)


def layer_manager_required(view):
    """
    Exige que el usuario pueda gestionar la capa (mismo criterio que style_layer_list:
    superusuario, creador de la capa o rol gestor) y, si la URL lleva style_id, que el
    estilo pertenezca a esa capa. La capa se toma de la URL o, si no, de POST['layer_id'].
    """
    @wraps(view)
    def wrap(request, *args, **kwargs):
        layer_id = kwargs.get('layer_id') or request.POST.get('layer_id')
        try:
            layer_id = int(layer_id)
        except (TypeError, ValueError):
            return _forbidden(request)
        if not service_utils.can_manage_layer(request, layer_id):
            return _forbidden(request)
        style_id = kwargs.get('style_id')
        if style_id is not None and not StyleLayer.objects.filter(style_id=style_id, layer_id=layer_id).exists():
            return _forbidden(request)
        return view(request, *args, **kwargs)
    return wrap

@login_required()
@staff_required
@layer_manager_required
def get_raster_statistics(request, layer_id):
    layer = Layer.objects.get(id=int(layer_id))
    datastore = Datastore.objects.get(id=layer.datastore_id)
    params = json.loads(datastore.connection_params)
    result = None
    if 'url' in params:
        result = utils.get_raster_stats(params['url'])
    if result:
        response = {
            'result': result
            }
    else:
        response = {}
        
    return HttpResponse(json.dumps(response, indent=4), content_type='application/json')


def delete_preview_style(request, name, gs, layer=None):
    styles = Style.objects.filter(name=name+'__tmp')
    if layer is not None:
        # Solo la vista previa de esta capa (o una suelta, sin capa): el nombre llega del navegador
        styles = styles.filter(Q(stylelayer__layer=layer) | Q(stylelayer__isnull=True)).distinct()
    success = True
    for style in styles:
        try:
            services.delete_style(style.id, gs)
            style.delete()
        except Exception:
            success = False
            pass
        
    return success


def _ai_style(request, layer_id):
    """Asistente «Sugerir estilo con IA» (lo aporta un plugin). None = sin botón; nunca rompe la página."""
    try:
        layer = Layer.objects.filter(id=int(layer_id)).first()
    except (TypeError, ValueError):
        return None
    if layer is None:
        return None
    return ai_assist.get(ai_assist.STYLE_SUGGESTION, request, layer)


def _style_saved_response(request, style, layer, gs, preview_name):
    """Pasos comunes tras guardar un estilo: borrar el preview temporal, recargar los
    nodos de GeoServer y, si es el estilo por defecto, regenerar la miniatura y vaciar
    la caché de teselas de la capa."""
    delete_preview_style(request, preview_name, gs, layer=layer)
    gs.reload_nodes()
    if style.is_default:
        gs.updateThumbnail(layer)
        if getattr(layer, 'cached', False):
            try:
                do_layer_cache_clear(layer, gs)
            except Exception:
                logger.exception('Error vaciando la caché de la capa %s', getattr(layer, 'name', ''))
    return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')


def _rule_to_dict(r):
    """Serialización de una regla para los editores (vistas *_update)."""
    return {
        'id': r.id,
        'name': r.name,
        'title': r.title,
        'abstract': '',
        'filter': r.filter,
        'minscale': r.minscale,
        'maxscale': r.maxscale,
        'order': r.order,
        'symbolizers': [utils.symbolizer_to_json(s)
                        for s in Symbolizer.objects.filter(rule=r).order_by('order')],
    }


def style_failure_response():
    message = utils.get_style_error() or _('Error creating style')
    utils.clear_style_error()
    return HttpResponse(json.dumps({'success': False, 'message': message}, indent=4), content_type='application/json')

@login_required()
@staff_required
def style_layer_list(request):
    # Obtener layers con optimización de consultas
    if request.user.is_superuser:
        layers_qs = Layer.objects.filter(external=False).select_related('layer_group')
    else:
        user_roles = auth_backend.get_roles(request)
        layers_qs = (Layer.objects.filter(created_by=request.user.username, external=False)
            | Layer.objects.filter(layermanagerole__role__in=user_roles, external=False)).distinct().select_related('layer_group')
    
    # Prefetch relacionado para evitar N+1 queries
    layers_qs = layers_qs.prefetch_related('stylelayer_set__style')
    
    # Aplicar búsqueda si se proporciona el parámetro 'search'
    search_query = request.GET.get('search', '').strip()
    if search_query:
        layers_qs = layers_qs.filter(
            Q(name__icontains=search_query) |
            Q(title__icontains=search_query) |
            Q(layer_group__name__icontains=search_query) |
            Q(layer_group__title__icontains=search_query)
        )
    
    # Paginar antes de construir los diccionarios
    page_layers, page_ctx = paginate(
        request,
        layers_qs,
        default_page_size=10,
        max_page_size=200,
        page_param="page",
        page_size_param="page_size",
    )
    
    # Construir la lista solo para los layers de la página actual
    ls = []
    for lyr in page_layers:
        # Usa el prefetch de stylelayer_set__style (antes se relanzaba la consulta por capa)
        layerStyles = lyr.stylelayer_set.all()
        styles = []
        for layerStyle in layerStyles:
            if not layerStyle.style.name.endswith('__tmp'):
                styles.append(layerStyle.style)
        ls.append({'layer': lyr, 'styles': styles})
    
    response = {
        'layerStyles': ls,
        'request': request,
        'search_query': search_query,
        **page_ctx,  # Agrega paginator/page_obj/page_size/etc al template
    }
    return render(request, 'style_layer_list.html', response)

@login_required()
@staff_required
@layer_manager_required
def style_layer_update(request, layer_id, style_id):
    style = Style.objects.get(id=int(style_id))
    
    if (style.type == 'US'):
        return redirect('unique_symbol_update', layer_id=layer_id, style_id=style_id)
    
    elif (style.type == 'UV'):
        return redirect('unique_values_update', layer_id=layer_id, style_id=style_id)
    
    elif (style.type == 'IN'):
        return redirect('intervals_update', layer_id=layer_id, style_id=style_id)
    
    elif (style.type == 'EX'):
        return redirect('expressions_update', layer_id=layer_id, style_id=style_id)
    
    elif (style.type == 'CP'):
        return redirect('clustered_points_update', layer_id=layer_id, style_id=style_id)
    
    elif (style.type == 'CT'):
        return redirect('color_table_update', layer_id=layer_id, style_id=style_id)
    
    elif (style.type == 'CS'):
        return redirect('custom_update', layer_id=layer_id, style_id=style_id)
    
    elif (style.type == 'MC'):
        return redirect('map_heat_update', layer_id=layer_id, style_id=style_id)

    elif (style.type == 'AG'):
        return redirect('area_aggregation_update', layer_id=layer_id, style_id=style_id)

    elif (style.type == 'MS'):
        return redirect('multiscale_update', layer_id=layer_id, style_id=style_id)

    # Tipos sin editor propio (p. ej. 'CH'): antes la vista devolvía None (error 500)
    return redirect('style_layer_list')
    
@login_required()
@staff_required
@layer_manager_required
def style_layer_delete(request):
    if request.method == 'POST':
        style_id = request.POST.get('style_id')
        layer_id = request.POST.get('layer_id')
        
        style = Style.objects.get(id=int(style_id))
        layer = Layer.objects.get(id=int(layer_id))
        if not StyleLayer.objects.filter(style=style, layer=layer).exists():
            return _forbidden(request)
        # Las vistas previas (<nombre>__tmp) no cuentan: con una presente se podía borrar el único estilo
        real_styles = StyleLayer.objects.filter(layer=layer).exclude(style__name__endswith=utils.PREVIEW_SUFFIX)

        message = ''
        success = False
        if real_styles.count() <= 1:
            message = _('The layer must contain at least one style')
        else:
            if (style.is_default):
                message = _('Can not delete a default style')
            else:
                try:
                    gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
                    services.delete_style(style_id, gs)
                    success = True
                    gs.reload_nodes()
                except Exception as e:
                    message = str(e)
                    pass
                
            
        return HttpResponse(json.dumps({'success': success, 'message': message}, indent=4), content_type='application/json')

@login_required()
@staff_required
@layer_manager_required
def select_legend_type(request, layer_id):
    layer = Layer.objects.get(id=int(layer_id))
    
    is_vectorial = False
    is_points = False
    is_polygons = False
    # Las capas de vistas SQL también son vectoriales (antes se les ofrecían las leyendas ráster)
    if layer.type in ('v_PostGIS', 'v_PostGIS_View'):
        is_vectorial = True
        try:
            params = json.loads(layer.datastore.connection_params)
            host = params['host']
            port = params['port']
            dbname = params['database']
            user = params['user']
            passwd = params['passwd']
            schema = params.get('schema', 'public')
            i = Introspect(database=dbname, host=host, port=port, user=user, password=passwd)
            rows = i.get_geometry_columns_info(layer.name, schema)
            i.close()
            for r in rows:
                if r[5] == 'MULTIPOINT' or r[5] == 'POINT':
                    is_points = True
                if r[5] == 'MULTIPOLYGON' or r[5] == 'POLYGON':
                    is_polygons = True
        except Exception as e:
            logger.exception('Error obteniendo las columnas geométricas de la capa %s', layer.name)
            if layer.type == 'v_PostGIS':
                raise
        
    is_view = False
    if layer.type == 'v_PostGIS_View':
        is_view = True
        
    response = {
        'layer': layer,
        'is_vectorial': is_vectorial,
        'is_view': is_view,
        'is_points': is_points,
        'is_polygons': is_polygons
    }
        
    response['ai_style'] = _ai_style(request, layer_id)
    return render(request, 'select_legend_type.html', response)

@login_required()
@staff_required
@layer_manager_required
def custom_add(request, layer_id):
    if request.method == 'POST':
        style_name = request.POST.get('style_name')
        style_title = request.POST.get('style_title')
        sld = request.POST.get('sld')
        
        is_default = request.POST.get('is_default') == 'true'
        layer = Layer.objects.get(id=int(layer_id))
        datastore = layer.datastore
        workspace = datastore.workspace
        server = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        style = services_custom.create_style(style_name, style_title, is_default, sld, layer, server)
        if style:
            return _style_saved_response(request, style, layer, server, style_name)
            
        else:
            return style_failure_response()
        
    else:                 
        response = services_custom.get_conf(request, layer_id)     
        return render(request, 'custom_add.html', response)
    
@login_required()
@staff_required
@layer_manager_required
def custom_update(request, layer_id, style_id):  
    if request.method == 'POST':
        style_name = request.POST.get('style_name')
        style_title = request.POST.get('style_title')
        sld = request.POST.get('sld')
            
        is_default = request.POST.get('is_default') == 'true'
        style = Style.objects.get(id=int(style_id))
        layer = Layer.objects.get(id=int(layer_id))
        datastore = layer.datastore
        workspace = datastore.workspace
        gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        style = services_custom.update_style(style_title, is_default, sld, layer, gs, style)
        if style:
            return _style_saved_response(request, style, layer, gs, style_name)
            
        else:
            return style_failure_response()
        
    else:
        style = Style.objects.get(id=int(style_id))
                         
        response = services_custom.get_conf(request, layer_id)
        response['style'] = style  
         
        return render(request, 'custom_update.html', response)
    
@login_required()
@staff_required
@layer_manager_required
def map_heat_add(request, layer_id):
    if request.method == 'POST':
        style_name = request.POST.get('style_name')
        style_title = request.POST.get('style_title')
        sld = request.POST.get('sld')
        
        is_default = request.POST.get('is_default') == 'true'
        layer = Layer.objects.get(id=int(layer_id))
        datastore = layer.datastore
        workspace = datastore.workspace
        server = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        style = services_map_heat.create_style(style_name, style_title, is_default, sld, layer, server)
        if style:
            return _style_saved_response(request, style, layer, server, style_name)
            
        else:
            return style_failure_response()
        
    else:                 
        response = services_map_heat.get_conf(request, layer_id)     
        return render(request, 'map_heat_add.html', response)
    
@login_required()
@staff_required
@layer_manager_required
def map_heat_update(request, layer_id, style_id):  
    if request.method == 'POST':
        style_name = request.POST.get('style_name')
        style_title = request.POST.get('style_title')
        sld = request.POST.get('sld')
            
        is_default = request.POST.get('is_default') == 'true'
        style = Style.objects.get(id=int(style_id))
        layer = Layer.objects.get(id=int(layer_id))
        datastore = layer.datastore
        workspace = datastore.workspace
        gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        style = services_map_heat.update_style(style_title, is_default, sld, layer, gs, style)
        if style:
            return _style_saved_response(request, style, layer, gs, style_name)
            
        else:
            return style_failure_response()
        
    else:
        style = Style.objects.get(id=int(style_id))
                         
        response = services_map_heat.get_conf(request, layer_id)
        response['style'] = style  
         
        return render(request, 'map_heat_update.html', response)
    

@login_required()
@staff_required
@layer_manager_required
def unique_symbol_add(request, layer_id):
    if request.method == 'POST':
        style_data = request.POST['style_data']
        json_data = json.loads(style_data)
        
        layer = Layer.objects.get(id=int(layer_id))
        datastore = layer.datastore
        workspace = datastore.workspace
        gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        style = services_unique_symbol.create_style(request, json_data, layer, gs)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:                 
        response = services_unique_symbol.get_conf(request, layer_id)     
        response['ai_style'] = _ai_style(request, layer_id)
        return render(request, 'unique_symbol_add.html', response)
    
@login_required()
@staff_required
@layer_manager_required
def unique_symbol_update(request, layer_id, style_id):  
    if request.method == 'POST':
        style_data = request.POST['style_data']
        json_data = json.loads(style_data)

        style = Style.objects.get(id=int(style_id))
        layer = Layer.objects.get(id=int(layer_id))
        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        style = services_unique_symbol.update_style(request, json_data, layer, gs, style)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:
        style = Style.objects.get(id=int(style_id))
        
        style_rules = Rule.objects.filter(style=style)
        rules = []
        rule = None
        for r in style_rules:
            rule = _rule_to_dict(r)
            rules.append(rule)
                         
        response = services_unique_symbol.get_conf(request, layer_id)
        
        response['style'] = style
        if style.minscale and int(style.minscale) >=0:
            response['minscale'] = int(style.minscale)
        if style.maxscale and int(style.maxscale) >=0:
            response['maxscale'] = int(style.maxscale)
        response['rules'] = utils.json_for_script(rules)   
        for r in rules:
            if r and r['filter']:
                if r['filter'] != '':
                    rule_filter = json.loads(r['filter'])
                    if 'field' in rule_filter:
                        response['property_name'] = rule_filter.get('field')    
                        
                    # Adaptación para garantizar compatibilidad con versiones anteriores
                    if 'property_name' in rule_filter:
                        response['property_name'] = rule_filter.get('property_name')   
         
        
        response['ai_style'] = _ai_style(request, layer_id)
        return render(request, 'unique_symbol_update.html', response)
    
    
def _area_aggregation_conf(request, layer_id):
    """Lo de símbolo único (los puntos) más lo que necesita el panel de la agregación por áreas."""
    from . import area_aggregation, editor_service
    layer = Layer.objects.get(id=int(layer_id))
    response = services_unique_symbol.get_conf(request, layer_id)
    extra = editor_service._aggregation_conf(layer)
    response['ag_point_fields'] = utils.json_for_script(extra['point_fields'])
    response['ag_numeric_fields'] = utils.json_for_script(extra['numeric_fields'])
    try:
        zones = area_aggregation.zone_candidates(request, layer)
    except Exception:
        logger.exception('Error obteniendo las capas de zonas de la capa %s', layer.name)
        zones = []
    response['ag_zones'] = utils.json_for_script(zones)
    return response


def _area_aggregation_save(request, layer_id, style=None):
    """Guarda un estilo AG desde la administración: style_data como el de símbolo único + aggregation."""
    from . import area_aggregation, services_area_aggregation
    json_data = json.loads(request.POST['style_data'])
    layer = Layer.objects.get(id=int(layer_id))
    try:
        config = area_aggregation.normalize(json_data.get('aggregation'))
        area_aggregation.resolve(request, layer, config)
        area_aggregation.cluster_breaks(layer, config)
    except area_aggregation.AggregationError as e:
        return HttpResponse(json.dumps({'success': False, 'message': str(e)}, indent=4), content_type='application/json')
    gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
    if style is None:
        saved = services_area_aggregation.create_style(request, json_data, layer, gs, config=config)
    else:
        saved = services_area_aggregation.update_style(request, json_data, layer, gs, style, config=config)
    if saved:
        return _style_saved_response(request, saved, layer, gs, json_data.get('name'))
    return style_failure_response()


def _area_aggregation_preview(request, layer_id, json_data):
    """Vista previa (<nombre>__tmp) de lo que dibuja GeoServer: puntos y agrupación de puntos."""
    from . import area_aggregation, services_area_aggregation
    layer = Layer.objects.get(id=int(layer_id))
    try:
        config = area_aggregation.normalize(json_data.get('aggregation'))
        area_aggregation.cluster_breaks(layer, config)
    except area_aggregation.AggregationError as e:
        return HttpResponse(json.dumps({'success': False, 'message': str(e)}, indent=4), content_type='application/json')
    gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
    tmp = StyleLayer.objects.filter(layer=layer, style__name=json_data.get('name', '') + '__tmp').select_related('style').first()
    json_data = dict(json_data, is_default=False)
    if tmp is None:
        style = services_area_aggregation.create_style(request, json_data, layer, gs, True, config=config)
    else:
        style = services_area_aggregation.update_style(request, json_data, layer, gs, tmp.style, True, config=config)
    if style:
        gs.reload_nodes()
        return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')
    return style_failure_response()


@login_required()
@staff_required
@layer_manager_required
def area_aggregation_add(request, layer_id):
    if request.method == 'POST':
        return _area_aggregation_save(request, layer_id)
    response = _area_aggregation_conf(request, layer_id)
    response['ag_config'] = 'null'
    return render(request, 'area_aggregation_add.html', response)


@login_required()
@staff_required
@layer_manager_required
def area_aggregation_update(request, layer_id, style_id):
    from . import area_aggregation
    style = Style.objects.get(id=int(style_id))
    if request.method == 'POST':
        return _area_aggregation_save(request, layer_id, style)
    response = _area_aggregation_conf(request, layer_id)
    response['style'] = style
    # Las reglas de la agrupación de puntos las genera el servidor: el editor solo ve las de los puntos
    rules = [_rule_to_dict(r) for r in Rule.objects.filter(style=style).order_by('order', 'id')
             if not (r.name or '').startswith(area_aggregation.CLUSTER_RULE_PREFIX)]
    response['rules'] = utils.json_for_script(rules)
    response['ag_config'] = utils.json_for_script(area_aggregation.load(style))
    return render(request, 'area_aggregation_update.html', response)


def _multiscale_conf(request, layer_id):
    """Página del editor de coropletas multiescala: la capa, las capas de polígonos y el encuadre."""
    from . import multiscale
    layer = Layer.objects.get(id=int(layer_id))
    response = services_custom.get_conf(request, layer_id)
    response['layer'] = layer
    response['ms_own'] = utils.json_for_script(multiscale.own_layer(layer))
    try:
        layers = multiscale.candidates(request, layer)
    except Exception:
        logger.exception('Error obteniendo las capas de polígonos para la capa %s', layer.name)
        layers = []
    response['ms_layers'] = utils.json_for_script(layers)
    response['ms_extent'] = utils.json_for_script(multiscale.extent_3857(layer))
    response['ms_config'] = 'null'
    return response


def _multiscale_config(request, layer, json_data):
    from . import multiscale
    config = multiscale.normalize(json_data.get('multiscale'))
    multiscale.resolve(request, layer, config)
    return multiscale.self_breaks(layer, config)


def _multiscale_save(request, layer_id, style=None):
    """Guarda un estilo MS: style_data = {name, title, is_default, multiscale}."""
    from . import multiscale, services_multiscale
    json_data = json.loads(request.POST['style_data'])
    layer = Layer.objects.get(id=int(layer_id))
    try:
        config = _multiscale_config(request, layer, json_data)
    except multiscale.AggregationError as e:
        return HttpResponse(json.dumps({'success': False, 'message': str(e)}, indent=4), content_type='application/json')
    gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
    if style is None:
        saved = services_multiscale.create_style(json_data, layer, gs, config)
    else:
        saved = services_multiscale.update_style(json_data, layer, gs, style, config)
    if saved:
        return _style_saved_response(request, saved, layer, gs, json_data.get('name'))
    return style_failure_response()


def _multiscale_preview(request, layer_id, json_data):
    """Vista previa (<nombre>__tmp) del nivel de la propia capa, como lo dibuja GeoServer."""
    from . import multiscale, services_multiscale
    layer = Layer.objects.get(id=int(layer_id))
    try:
        config = _multiscale_config(request, layer, json_data)
    except multiscale.AggregationError as e:
        return HttpResponse(json.dumps({'success': False, 'message': str(e)}, indent=4), content_type='application/json')
    gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
    tmp = StyleLayer.objects.filter(layer=layer, style__name=json_data.get('name', '') + '__tmp').select_related('style').first()
    json_data = dict(json_data, is_default=False)
    if tmp is None:
        style = services_multiscale.create_style(json_data, layer, gs, config, is_preview=True)
    else:
        style = services_multiscale.update_style(json_data, layer, gs, tmp.style, config, is_preview=True)
    if style:
        gs.reload_nodes()
        return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')
    return style_failure_response()


@login_required()
@staff_required
@layer_manager_required
def multiscale_add(request, layer_id):
    if request.method == 'POST':
        return _multiscale_save(request, layer_id)
    return render(request, 'multiscale_add.html', _multiscale_conf(request, layer_id))


@login_required()
@staff_required
@layer_manager_required
def multiscale_update(request, layer_id, style_id):
    from . import multiscale
    style = get_object_or_404(Style, id=int(style_id), stylelayer__layer_id=int(layer_id))
    if request.method == 'POST':
        return _multiscale_save(request, layer_id, style)
    response = _multiscale_conf(request, layer_id)
    response['style'] = style
    response['ms_config'] = utils.json_for_script(multiscale.load(style))
    return render(request, 'multiscale_add.html', response)


@login_required()
@staff_required
@layer_manager_required
def unique_values_add(request, layer_id, style_id=None):
    if request.method == 'POST':
        style_data = request.POST['style_data']
        json_data = json.loads(style_data)
        
        layer = Layer.objects.get(id=int(layer_id))
        datastore = layer.datastore
        workspace = datastore.workspace
        gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        style = services_unique_values.create_style(request, json_data, layer, gs)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:             
        response = services_unique_values.get_conf(request, layer_id) 
        color_ramps = ColorRampLibrary.objects.all()        
        response["ramp_libraries"] = color_ramps
        
        response['ai_style'] = _ai_style(request, layer_id)
        return render(request, 'unique_values_add.html', response)
    
@login_required()
@staff_required
@layer_manager_required
def unique_values_update(request, layer_id, style_id):  
    if request.method == 'POST':
        style_data = request.POST['style_data']
        json_data = json.loads(style_data)
        
        style = Style.objects.get(id=int(style_id))
        layer = Layer.objects.get(id=int(layer_id))
        datastore = layer.datastore
        workspace = datastore.workspace
        gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        style = services_unique_values.update_style(request, json_data, layer, gs, style)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:                
        style = Style.objects.get(id=int(style_id))
        
        style_rules = Rule.objects.filter(style=style)
        rules = []
        for r in style_rules:
            rule = _rule_to_dict(r)
            rules.append(rule)
                         
        response = services_unique_values.get_conf(request, layer_id)
        
        response['style'] = style
        if style.minscale and int(style.minscale) >=0:
            response['minscale'] = int(style.minscale)
        if style.maxscale and int(style.maxscale) >=0:
            response['maxscale'] = int(style.maxscale)
        response['rules'] = utils.json_for_script(rules)   
        for r in rules:
            if r and r['filter']:
                if r['filter'] != '':
                    rule_filter = json.loads(r['filter'])
                    if 'field' in rule_filter:
                        response['property_name'] = rule_filter.get('field')    
                        
                    # Adaptación para garantizar compatibilidad con versiones anteriores
                    if 'property_name' in rule_filter:
                        response['property_name'] = rule_filter.get('property_name')    
        
        color_ramps = ColorRampLibrary.objects.all()        
        response["ramp_libraries"] = color_ramps
        
        response['ai_style'] = _ai_style(request, layer_id)
        return render(request, 'unique_values_update.html', response)
    
@login_required()
@staff_required
def get_unique_values(request):
    if request.method == 'POST':
        layer_id = request.POST.get('layer_id')
        field = request.POST.get('field')
        
        layer = Layer.objects.get(id=layer_id)
        if not (layer.created_by == request.user.username or service_utils.can_read_layer(request, layer)):
            return HttpResponseForbidden(json.dumps({'values': []}), content_type='application/json')
        i, source_name, schema = layer.get_db_connection()
        with i as c:
            unique_fields = c.get_unique_values(schema, source_name, field)
            return HttpResponse(json.dumps({'values': unique_fields}, indent=4), content_type='application/json')

@login_required()
@staff_required
@layer_manager_required
def remove_temporal_preview(request):
    if request.method == 'POST':
        name = request.POST['name']
        layer_id = request.POST['layer_id']
        layer = Layer.objects.get(id=int(layer_id))
        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        delete_preview_style(request, name, gs, layer=layer)
        gs.reload_nodes()
        
    return HttpResponse(json.dumps({'success': 'OK'}, indent=4), content_type='application/json')
    
@login_required()
@staff_required
@layer_manager_required
def intervals_add(request, layer_id):
    if request.method == 'POST':
        style_data = request.POST['style_data']
        json_data = json.loads(style_data)

        layer = Layer.objects.get(id=int(layer_id))
        datastore = layer.datastore
        workspace = datastore.workspace
        gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        style = services_intervals.create_style(request, json_data, layer, gs)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:         
        response = services_intervals.get_conf(request, layer_id) 
        color_ramps = ColorRampLibrary.objects.all()        
        response["ramp_libraries"] = color_ramps
        
        response['ai_style'] = _ai_style(request, layer_id)
        return render(request, 'intervals_add.html', response)


@login_required()
@staff_required
@layer_manager_required
def update_preview(request, layer_id):
    if request.method == 'POST':
        style_type = request.POST['style']
        if style_type == 'CS':
            style_name = request.POST.get('style_name')
            style_title = request.POST.get('style_title')
            sld = request.POST.get('sld')
            
            is_default = request.POST.get('is_default') == 'true'
            layer = Layer.objects.get(id=layer_id)
            layer_styles = StyleLayer.objects.filter(layer_id=layer.id)
            style = None
            for layer_style in layer_styles:
                stl = Style.objects.get(id=layer_style.style_id)
                if stl.name == style_name + '__tmp':
                    style = stl
            
            gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
            if not style:
                style = services_custom.create_style(style_name, style_title, is_default, sld, layer, gs, True)
                if style:
                    gs.reload_nodes()
                    return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')
            else:    
                style = services_custom.update_style(style_title, is_default, sld, layer, gs, style, True)
                if style:
                    gs.reload_nodes()
                    return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')
        elif style_type == 'MC':
            style_name = request.POST.get('style_name')
            style_title = request.POST.get('style_title')
            sld = request.POST.get('sld')
            
            is_default = request.POST.get('is_default') == 'true'
            layer = Layer.objects.get(id=layer_id)
            layer_styles = StyleLayer.objects.filter(layer_id=layer.id)
            style = None
            for layer_style in layer_styles:
                stl = Style.objects.get(id=layer_style.style_id)
                if stl.name == style_name + '__tmp':
                    style = stl
            
            gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
            if not style:
                style = services_map_heat.create_style(style_name, style_title, is_default, sld, layer, gs, True)
                if style:
                    gs.reload_nodes()
                    return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')
            else:    
                style = services_map_heat.update_style(style_title, is_default, sld, layer, gs, style, True)
                if style:
                    gs.reload_nodes()
                    return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')    
        else:
            style_data = request.POST['style_data']
            json_data = json.loads(style_data)
            name = json_data.get('name')
            services = None
            
            if style_type == 'UV':
                services = services_unique_values
            elif style_type == 'US':
                services = services_unique_symbol
            elif style_type == 'IN':
                services = services_intervals
            elif style_type == 'EX':
                services = services_expressions
            elif style_type == 'CT':
                services = services_color_table
            elif style_type == 'CP':
                services = services_clustered_points
            elif style_type == 'AG':
                return _area_aggregation_preview(request, layer_id, json_data)
            elif style_type == 'MS':
                return _multiscale_preview(request, layer_id, json_data)

            
            if services:
                layer = Layer.objects.get(id=layer_id)
                layer_styles = StyleLayer.objects.filter(layer_id=layer.id)
                style = None
                for layer_style in layer_styles:
                    stl = Style.objects.get(id=layer_style.style_id)
                    if stl.name == name + '__tmp':
                        style = stl
                
                gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
                if not style:
                    style = services.create_style(request, json_data, layer, gs, True)
                    if style:
                        gs.reload_nodes()
                        return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')
                else:    
                    style = services.update_style(request, json_data, layer, gs, style, True)
                    if style:
                        gs.reload_nodes()
                        return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')
            
    return style_failure_response()
 
 
@login_required()
@staff_required
@layer_manager_required
def intervals_update(request, layer_id, style_id):
    if request.method == 'POST':
        style_data = request.POST['style_data']
        json_data = json.loads(style_data)
        
        style = Style.objects.get(id=int(style_id))
        layer = Layer.objects.get(id=int(layer_id))
        datastore = layer.datastore
        workspace = datastore.workspace
        gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        style = services_intervals.update_style(request, json_data, layer, gs, style)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:                
        style = Style.objects.get(id=int(style_id))
        
        style_rules = Rule.objects.filter(style=style)
        rules = []
        num_rules = 0
        for r in style_rules:
            rule = _rule_to_dict(r)
            rules.append(rule)
            if not r.name.endswith('_text'):
                num_rules = num_rules + 1 
                         
        response = services_intervals.get_conf(request, layer_id)
        
        response['style'] = style
        if style.minscale and int(style.minscale) >=0:
            response['minscale'] = int(style.minscale)
        if style.maxscale and int(style.maxscale) >=0:
            response['maxscale'] = int(style.maxscale)
        response['rules'] = utils.json_for_script(rules)
        # (Antes se leía antes `rule`, la última del bucle: NameError sin reglas y AttributeError si
        # su filtro era una lista; el bucle de abajo ya obtiene el campo.)
        for r in rules:
            if r and r['filter']:
                if r['filter'] != '':
                    filter_json = json.loads(r['filter'])
                    if isinstance(filter_json, list):
                        if filter_json and isinstance(filter_json[0], dict):
                            response['property_name'] = filter_json[0].get('field')
                    elif isinstance(filter_json, dict):
                        response['property_name'] = filter_json.get('field')

        response['intervals'] = num_rules
        
        color_ramps = ColorRampLibrary.objects.all()        
        response["ramp_libraries"] = color_ramps
        
        response['ai_style'] = _ai_style(request, layer_id)
        return render(request, 'intervals_update.html', response)
    
@login_required()
@staff_required
@layer_manager_required
def get_minmax_values(request):
    layer_id = request.POST.get('layer_id')
    field = request.POST.get('field')

    lyr = Layer.objects.get(id=int(layer_id))
    # {'min', 'max'} o {} (sin valores, campo no numérico o error): Intervals.js avisa en ese caso
    response = utils.layer_field_minmax(lyr, field) or {}
    return HttpResponse(json.dumps(response), content_type='application/json')
    
    
@login_required()
@staff_required
@layer_manager_required
def clustered_points_add(request, layer_id):
    if request.method == 'POST':
        style_data = request.POST['style_data']
        json_data = json.loads(style_data)
        

        layer = Layer.objects.get(id=int(layer_id))
        datastore = layer.datastore
        workspace = datastore.workspace
        gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        style = services_clustered_points.create_style(request, json_data, layer, gs)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:                 
        response = services_expressions.get_conf(request, layer_id) 
        return render(request, 'clustered_points_add.html', response)

@login_required()
@staff_required
@layer_manager_required
def clustered_points_update(request, layer_id, style_id):  
    if request.method == 'POST':
        style_data = request.POST['style_data']
        json_data = json.loads(style_data)
        
        style = Style.objects.get(id=int(style_id))
        layer = Layer.objects.get(id=int(layer_id))
    
        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        style = services_clustered_points.update_style(request, json_data, layer, gs, style)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:                
        style = Style.objects.get(id=int(style_id))
        
        style_rules = Rule.objects.filter(style=style).order_by('order', 'id')
        rules = []
        for r in style_rules:
            rule = _rule_to_dict(r)
            rules.append(rule)
                         
        response = services_expressions.get_conf(request, layer_id)
        
        response['style'] = style
        if style.minscale and int(style.minscale) >=0:
            response['minscale'] = int(style.minscale)
        if style.maxscale and int(style.maxscale) >=0:
            response['maxscale'] = int(style.maxscale)
        response['rules'] = utils.json_for_script(rules)        
        
        return render(request, 'clustered_points_update.html', response)
    

@login_required()
@staff_required
@layer_manager_required
def expressions_add(request, layer_id):
    if request.method == 'POST':
        style_data = request.POST['style_data']
        json_data = json.loads(style_data)

        layer = Layer.objects.get(id=int(layer_id))
        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        style =services_expressions.create_style(request, json_data, layer, gs)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:                 
        response = services_expressions.get_conf(request, layer_id) 
        return render(request, 'expressions_add.html', response)
    
@login_required()
@staff_required
@layer_manager_required
def expressions_update(request, layer_id, style_id):  
    if request.method == 'POST':
        style_data = request.POST['style_data']
        json_data = json.loads(style_data)
        
        style = Style.objects.get(id=int(style_id))
        layer = Layer.objects.get(id=int(layer_id))
        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        style = services_expressions.update_style(request, json_data, layer, gs, style)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:                
        style = Style.objects.get(id=int(style_id))
        
        style_rules = Rule.objects.filter(style=style)
        rules = []
        for r in style_rules:
            rule = _rule_to_dict(r)
            rules.append(rule)
                         
        response = services_expressions.get_conf(request, layer_id)
        
        response['style'] = style
        if style.minscale and int(style.minscale) >=0:
            response['minscale'] = int(style.minscale)
        if style.maxscale and int(style.maxscale) >=0:
            response['maxscale'] = int(style.maxscale)
        response['rules'] = utils.json_for_script(rules)        
        
        return render(request, 'expressions_update.html', response)
    
    
@login_required()
@staff_required
@layer_manager_required
def color_table_add(request, layer_id):
    if request.method == 'POST':
        style_data = request.POST['style_data']
        has_custom_legend = request.POST['has_custom_legend']
        json_data = json.loads(style_data)
        

        layer = Layer.objects.get(id=int(layer_id))
        datastore = layer.datastore
        workspace = datastore.workspace
        gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        style = services_color_table.create_style(request, json_data, layer, gs, False, has_custom_legend)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:                 
        response = services_color_table.get_conf(request, layer_id)    
        color_ramps = ColorRampLibrary.objects.all()        
        response["ramp_libraries"] = color_ramps 
        return render(request, 'color_table_add.html', response)
    
@login_required()
@staff_required
@layer_manager_required
def color_table_update(request, layer_id, style_id):  
    if request.method == 'POST':
        style_data = request.POST['style_data']
        has_custom_legend = request.POST['has_custom_legend']
        json_data = json.loads(style_data)
        
        style = Style.objects.get(id=int(style_id))
        layer = Layer.objects.get(id=int(layer_id))
        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        style = services_color_table.update_style(request, json_data, layer, gs, style, False, has_custom_legend)
        if style:
            return _style_saved_response(request, style, layer, gs, json_data.get('name'))
            
        else:
            return style_failure_response()
        
    else:
        style = Style.objects.get(id=int(style_id))
        
        r = Rule.objects.get(style=style)
        rs = RasterSymbolizer.objects.get(rule=r)
        cm = ColorMap.objects.get(id=rs.color_map.id)
        entries = []
        for e in ColorMapEntry.objects.filter(color_map=cm).order_by('order'):
            entries.append(utils.entry_to_json(e))
            
        rule = {
            'id': r.id,
            'name': r.name,
            'title': r.title,
            'abstract': '',
            'filter': '',
            'minscale': r.minscale,
            'maxscale': r.maxscale,
            'order': r.order,
            'entries': entries
        }
                         
        response = services_color_table.get_conf(request, layer_id)
        
        response['style'] = style
        # Estilos guardados antes de 12/2026: la escala solo estaba en la regla (el estilo, a None)
        minscale = style.minscale if style.minscale is not None and style.minscale > 0 else r.minscale
        maxscale = style.maxscale if style.maxscale is not None and style.maxscale > 0 else r.maxscale
        if minscale and int(minscale) >=0:
            response['minscale'] = int(minscale)
        if maxscale and int(maxscale) >=0:
            response['maxscale'] = int(maxscale)
        response['rule'] = utils.json_for_script(rule)        
        
        color_ramps = ColorRampLibrary.objects.all()        
        response["ramp_libraries"] = color_ramps
        
        return render(request, 'color_table_update.html', response)
    
    
@login_required()
@staff_required
def sld_download(request, style_id):
    style = get_object_or_404(Style, id=style_id)
    style_layer = StyleLayer.objects.filter(style=style).select_related('layer').first()
    if style_layer is None:
        return HttpResponse(status=404)
    if not service_utils.can_manage_layer(request, style_layer.layer):
        return _forbidden(request)
    layer = style_layer.layer
    datastore = Datastore.objects.get(id=layer.datastore_id)
    workspace = Workspace.objects.get(id=datastore.workspace_id)
    gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
    gs_style = gs.getStyle(style.name)
    if gs_style is None or not gs_style.sld_body:
        return HttpResponse(status=404)
    filename = "{}.sld".format(style.name)
    body = gs_style.sld_body
    if style.type in ('AG', 'MS'):
        # La configuración va dentro, para que «Importar SLD» recree la agrupación por áreas
        # o las coropletas multiescala
        from . import area_aggregation
        body = area_aggregation.embed_in_sld(body, area_aggregation.load(style))
    response = HttpResponse(body, content_type='application/xml')
    response['Content-Disposition'] = 'attachment; filename="{}"'.format(filename)
    return response


@login_required()
@staff_required
@layer_manager_required
def sld_import(request, layer_id):
    layer = Layer.objects.get(id=int(layer_id))
    workspace = Datastore.objects.get(id=layer.datastore_id).workspace
    # Primer nombre libre (el nº de estilos podía coincidir con uno que ya existe)
    default_name = workspace.name + '_' + layer.name + '_' + str(utils.get_next_index(layer))
    response = {'layer_id': layer_id, 'style_name': default_name, 'style_title': ''}
    if request.method != 'POST':
        return render(request, 'sld_import.html', response)

    from .editor_service import STYLE_NAME_RE, TMP_SUFFIX
    style_name = (request.POST.get('sld-name') or '').strip()
    style_title = (request.POST.get('sld-title') or '').strip()[:150]
    response.update({'style_name': style_name or default_name, 'style_title': style_title})
    is_default = 'style-is-default' in request.POST
    if not style_name or len(style_name) > 100 - len(TMP_SUFFIX) or not STYLE_NAME_RE.match(style_name) \
            or style_name.endswith(TMP_SUFFIX):
        response['message'] = _('Invalid style name')
    elif Style.objects.filter(name=style_name).exists():
        response['message'] = _('There is already a style named') + ' ' + style_name
    elif 'sld-file' not in request.FILES:
        response['message'] = _('You must select a file')
    else:
        gs = geographic_servers.get_instance().get_server_by_id(workspace.server.id)
        # Un estilo de GeoServer ajeno a gvSIG con ese nombre no se pisa (ver new_style_name_error)
        name_error = utils.new_style_name_error(gs, style_name, layer)
        if name_error:
            response['message'] = name_error
            return render(request, 'sld_import.html', response)
        # services.sld_import(name, is_default, layer_id, file, mapservice, ...): antes se pasaba
        # también request, que acababa en mapservice (y gs en style_type) y la importación fallaba
        try:
            imported = services.sld_import(style_name, is_default, layer_id, request.FILES['sld-file'], gs,
                                           title=style_title or None)
        except Exception:
            # SLD mal formado u otro fallo: la importación se deshace entera (sld_import es atómico)
            logger.exception('sld_import: error importing %s', style_name)
            imported = False
        if imported:
            gs.reload_nodes()
            return redirect('style_layer_list')
        response['message'] = _('Error importing SLD')
    return render(request, 'sld_import.html', response)


# --- Copiar estilo de otra capa (style_copy.py) ------------------------------------------------

def _style_copy_json(data, status=200):
    return HttpResponse(json.dumps(data), content_type='application/json', status=status)


@login_required()
@staff_required
@layer_manager_required
def style_copy(request, layer_id):
    """Página «Copiar de otra capa»: elegir capa y estilo de origen y crear la copia en esta capa."""
    from . import style_copy as copy_service
    from .editor_service import EditorError
    layer = get_object_or_404(Layer.objects.select_related('datastore__workspace__server'), id=int(layer_id))
    response = {'layer': layer, 'style_title': '', 'is_default': False}
    if request.method != 'POST':
        return render(request, 'style_copy.html', response)
    title = (request.POST.get('style-title') or '').strip()[:100]
    is_default = 'style-is-default' in request.POST
    response.update({'style_title': title, 'is_default': is_default})
    try:
        source_layer, style = copy_service.get_source(request, request.POST.get('source-layer'),
                                                      request.POST.get('source-style'))
        gs = geographic_servers.get_instance().get_server_by_id(layer.datastore.workspace.server.id)
        copy_service.copy_style(source_layer, style, layer, gs, is_default=is_default, title=title)
    except EditorError as exc:
        response['message'] = _('Choose the style to copy') if exc.status == 404 else str(exc)
        return render(request, 'style_copy.html', response)
    except Exception:
        logger.exception('Error copiando un estilo a la capa %s', layer.name)
        response['message'] = _('Error creating style')
        return render(request, 'style_copy.html', response)
    return redirect('style_layer_list')


@login_required()
@staff_required
@layer_manager_required
@require_GET
def style_copy_sources(request, layer_id):
    """JSON: capas legibles con estilos que se pueden copiar a esta capa (?q= filtra por título o nombre)."""
    from . import style_copy as copy_service
    layer = get_object_or_404(Layer, id=int(layer_id))
    items = copy_service.source_layers(request, layer, query=(request.GET.get('q') or '')[:100])
    return _style_copy_json({'ok': True, 'layers': items})


@login_required()
@staff_required
@layer_manager_required
@require_GET
def style_copy_check(request, layer_id):
    """JSON: avisos antes de copiar (campos que faltan, geometría distinta, tipo no copiable)."""
    from . import style_copy as copy_service
    from .editor_service import EditorError
    layer = get_object_or_404(Layer, id=int(layer_id))
    try:
        source_layer, style = copy_service.get_source(request, request.GET.get('source_layer'),
                                                      request.GET.get('source_style'))
    except EditorError as exc:
        return _style_copy_json({'ok': False, 'error': _('Not found')}, status=exc.status)
    return _style_copy_json({'ok': True, 'check': copy_service.check_copy(source_layer, style, layer)})


@login_required()
@staff_required
def color_ramp_add(request, color_ramp_folder_id):
    folder = ColorRampFolder.objects.get(id=int(color_ramp_folder_id))
    if request.method == 'POST': 
        name = request.POST.get('colorramp-name')
        definition = request.POST.get('colorramp-definition')  
        colorrampfolder = ColorRampFolder.objects.get(id=int(color_ramp_folder_id))      

        definition = utils.clean_color_ramp_definition(definition)
        if definition is None:
            return render(request, 'color_ramp_add.html', {
                'folder': folder, 'message': _('Two or more color definitions are required')})
        if name != '' and re.match("^[a-z0-9_]*$", name):
            colorramp = ColorRamp(
                name = name,
                definition = definition,
                color_ramp_folder_id = colorrampfolder.id
            )
            colorramp.save()         
            response = {
                'library': folder.color_ramp_library,
                'folder': folder,
                'color_ramps': ColorRamp.objects.filter(color_ramp_folder_id=folder.id)
            }
            return redirect('/gvsigonline/symbology/color_ramp_folder_update/'+str(colorrampfolder.id)+'/')
        
        else:
            
            response = {
                'folder': folder,
                'message': _('You must enter a correct name for the color ramp (without uppercases, whitespaces or other special characters)')
            
            }
            return render(request, 'color_ramp_add.html', response)
    
    else:   
        response = {
            'folder': folder
        }
        return render(request, 'color_ramp_add.html', response)
  
    
@login_required()
@staff_required
def color_ramp_update(request, color_ramp_id):      
    cramp = ColorRamp.objects.get(id=int(color_ramp_id))
    if request.method == 'POST': 
        name = request.POST.get('colorramp-name')
        lib_description = utils.clean_color_ramp_definition(request.POST.get('colorramp-definition'))
        if lib_description is None:
            return render(request, 'color_ramp_update.html', {
                'message': _('Two or more color definitions are required'), 'color_ramp': cramp})

        if name != '' and re.match("^[a-z0-9_]*$", name):
            cramp.name = name
            cramp.definition = lib_description
            cramp.save()
        else:
            message = _('You must enter a correct name for the color ramp (without uppercases, whitespaces or other special characters)')
            response = {
                'message': message,
                'color_ramp': cramp,
            }
            
            return render(request, 'color_ramp_update.html', response)
     
        return redirect('/gvsigonline/symbology/color_ramp_folder_update/'+str(cramp.color_ramp_folder_id)+'/')
    
    else:   
        response = {
            'color_ramp': cramp,
        }
        return render(request, 'color_ramp_update.html', response)

@login_required()
@staff_required
def color_ramp_library_export(request, color_ramp_library_id):
    library = ColorRampLibrary.objects.get(id=int(color_ramp_library_id))
    folders = ColorRampFolder.objects.filter(color_ramp_library_id=library.id)
    
    folders_json = {}
    for folder in folders:
        folders_json[folder.name] = ColorRamp.objects.filter(color_ramp_folder_id=folder.id)
    
    try:
        response = services_library.export_ramp_color_library(library, folders_json)
        return response
        
    except Exception as e:
        message = str(e)
        return HttpResponse(json.dumps({'message':message}, indent=4), content_type='application/json')


@login_required()
@staff_required
@require_POST
def color_ramp_delete(request, color_ramp_id):
    colorramp = ColorRamp.objects.get(id=int(color_ramp_id))
    folder_id = colorramp.color_ramp_folder.id
    folder = ColorRampFolder.objects.get(id=int(folder_id))
    colorramp.delete()
    
    return redirect('/gvsigonline/symbology/color_ramp_folder_update/'+str(folder.id)+'/')


@staff_required
def color_ramp_library_list(request):
    response = {
        'libraries': ColorRampLibrary.objects.all()
    }
    return render(request, 'color_ramp_library_list.html', response)


@login_required()
@staff_required
def color_ramp_library_add(request):
    if request.method == 'POST': 
        name = request.POST.get('library-name')
        description = request.POST.get('library-description')        

        if name and re.match("^[a-z0-9_]*$", name):
            if ColorRampLibrary.objects.filter(name=name).exists():
                return render(request, 'color_ramp_library_add.html', {'message': _('There is already a library with that name')})
            library = ColorRampLibrary(
                name = name,
                description = description
            )
            library.save()         
            return redirect('color_ramp_library_list')
        
        else:
            message = _('You must enter a correct name for the library (without uppercases, whitespaces or other special characters)')
            return render(request, 'color_ramp_library_add.html', {'message': message})
    
    else:   
        return render(request, 'color_ramp_library_add.html', {})


@login_required()
@staff_required
def color_ramp_library_update(request, color_ramp_library_id):      
    if request.method == 'POST': 
        lib_description = request.POST.get('library-description')

        library = ColorRampLibrary.objects.get(id=int(color_ramp_library_id))
        library.description = lib_description
        library.save()
        
        return redirect('color_ramp_library_list')
    
    else:   
        library = ColorRampLibrary.objects.get(id=int(color_ramp_library_id))
            
        response = {
            'library': library,
            'folders': ColorRampFolder.objects.filter(color_ramp_library_id=library.id)
        }
        return render(request, 'color_ramp_library_update.html', response)


@login_required()
@staff_required
@require_POST
def color_ramp_library_delete(request, color_ramp_library_id):
    lib = ColorRampLibrary.objects.get(id=int(color_ramp_library_id))
    lib.delete()
    return redirect('color_ramp_library_list')

 
@login_required()
@staff_required
def color_ramp_library_import(request):
    if request.method == 'POST': 
        name = request.POST.get('library-name')
        description = request.POST.get('library-description')
        message = ''
        
        try:            
            if name != '' and not re.match("^[a-z0-9_]*$", name):
                message = _('You must enter a correct name for the library (without uppercases, whitespaces or other special characters)')
            
            elif name and ColorRampLibrary.objects.filter(name=name).exists():
                message = _('There is already a library with that name')

            elif name != '' and 'library-file' in request.FILES: 
                services_library.upload_color_ramp_library(name, description, request.FILES['library-file'])                
                return redirect('color_ramp_library_list')
            
            elif name == '' and 'library-file' in request.FILES:
                message = _('You must enter a name for the library')
                
            elif name != '' and not 'library-file' in request.FILES:
                message = _('You must select a file')
                
            elif name == '' and not 'library-file' in request.FILES:
                message = _('You must enter a name for the library and select a file')
                
            return render(request, 'color_ramp_library_import.html', {'message': message})
        
        except Exception as e:
            logger.exception('color_ramp_library_import: error al importar la biblioteca %s', name)
            message = str(e)            
            return render(request, 'color_ramp_library_import.html', {'message': message})
    
    else:   
        return render(request, 'color_ramp_library_import.html', {})
    

@login_required()
@staff_required
def color_ramp_folder_add(request, color_ramp_library_id):
    if request.method == 'POST': 
        name = request.POST.get('library-name')
        description = request.POST.get('library-description')        
        library = ColorRampLibrary.objects.get(id=int(color_ramp_library_id))
        
        if name and re.match("^[a-z0-9_]*$", name):
            if ColorRampFolder.objects.filter(name=name, color_ramp_library_id=library.id).exists():
                return render(request, 'color_ramp_folder_add.html', {
                    'library': library, 'message': _('There is already a folder with that name')})
            folder = ColorRampFolder(
                name = name,
                description = description,
                color_ramp_library_id = library.id
            )
            folder.save()         
            response = {
                'folder': folder
            }
            return redirect('/gvsigonline/symbology/color_ramp_folder_update/'+str(folder.id)+'/')
        
        else:
            response = {
                'library': library,
                'message': _('You must enter a correct name for the library (without uppercases, whitespaces or other special characters)')
            }
            return render(request, 'color_ramp_folder_add.html', response)
    
    else:   
        library = ColorRampLibrary.objects.get(id=int(color_ramp_library_id))
        response = {
            'library': library
        }
        return render(request, 'color_ramp_folder_add.html', response)


@login_required()
@staff_required
def color_ramp_folder_update(request, color_ramp_folder_id):      
    if request.method == 'POST': 
        lib_description = request.POST.get('folder-description')

        folder = ColorRampFolder.objects.get(id=int(color_ramp_folder_id))
        folder.description = lib_description
        folder.save()
        # redirección tras el POST (antes se pintaba la biblioteca en la URL de la carpeta)
        return redirect('color_ramp_library_update', color_ramp_library_id=folder.color_ramp_library.id)

    
    else:   
        folder = ColorRampFolder.objects.get(id=int(color_ramp_folder_id))
        color_ramps = ColorRamp.objects.filter(color_ramp_folder_id=folder.id).order_by('id')
            
        response = {
            'library': folder.color_ramp_library,
            'folder': folder,
            'color_ramps': color_ramps
        }
        return render(request, 'color_ramp_folder_update.html', response)

@login_required()
@staff_required
@require_POST
def color_ramp_folder_delete(request, color_ramp_folder_id):
    folder = ColorRampFolder.objects.get(id=int(color_ramp_folder_id))
    library_id = folder.color_ramp_library.id
    library = ColorRampLibrary.objects.get(id=int(library_id))
    folder.delete()
    return redirect('color_ramp_library_update', color_ramp_library_id=library.id)


  
@staff_required
def library_list(request):
    libraries = Library.objects.all()
    response = {
        'libraries': libraries,
        # símbolos avanzados por biblioteca: al exportar se avisa y se ofrece la exportación compatible
        'advanced_counts': utils.json_for_script(
            dict((str(lib.id), services_library.advanced_symbol_count(lib)) for lib in libraries)),
    }
    return render(request, 'library_list.html', response)

@login_required()
@staff_required
def library_add(request):
    if request.method == 'POST': 
        name = request.POST.get('library-name')
        description = request.POST.get('library-description')        

        if name and re.match("^[a-z0-9_]*$", name):
            # el nombre es también la carpeta de los gráficos en disco: no puede repetirse
            if Library.objects.filter(name=name).exists():
                return render(request, 'library_add.html', {'message': _('There is already a library with that name')})
            library = Library(
                name = name,
                description = description
            )
            library.save()         
            return redirect('library_list')
        
        else:
            message = _('You must enter a correct name for the library (without uppercases, whitespaces or other special characters)')
            return render(request, 'library_add.html', {'message': message})
    
    else:   
        return render(request, 'library_add.html', {})

    
@login_required()
@staff_required
def library_update(request, library_id):      
    if request.method == 'POST': 
        lib_description = request.POST.get('library-description')

        library = Library.objects.get(id=int(library_id))
        library.description = lib_description
        library.save()
        
        return redirect('library_list')
    
    else:   
        library = Library.objects.get(id=int(library_id))
        library_rules = LibraryRule.objects.filter(library_id=library_id)
        rules = []
        for lr in library_rules:
            r = Rule.objects.get(id=lr.rule.id)
            symbolizers = []
            for s in Symbolizer.objects.filter(rule=r).order_by('order'):
                symbolizers.append(utils.symbolizer_to_json(s))
                
            rule = {
                'id': r.id,
                'name': r.name,
                'title': r.title,
                'minscale': -1,
                'maxscale': -1,
                'order': r.order,
                'symbolizers': utils.json_for_script(symbolizers)
            }
            rules.append(rule)
        
        gs = geographic_servers.get_instance().get_default_server()
        server = geographic_servers.get_instance().get_server_model(gs.id)
        wms_url = server.getWmsEndpoint(relative=True)
        response = {
            'library': library,
            'rules': rules,
            'advanced_symbols': services_library.advanced_symbol_count(library),
            'preview_point_url': wms_url + '?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_point',
            'preview_line_url': wms_url + '?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_line',
            'preview_polygon_url': wms_url + '?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_polygon'
        }
        return render(request, 'library_update.html', response)
    

@login_required()
@staff_required
def library_import(request):
    if request.method == 'POST': 
        name = request.POST.get('library-name')
        description = request.POST.get('library-description')
        message = ''
        
        try:            
            if name != '' and not re.match("^[a-z0-9_]*$", name):
                message = _('You must enter a correct name for the library (without uppercases, whitespaces or other special characters)')
            
            elif name != '' and 'library-file' in request.FILES: 
                services_library.upload_library(name, description, request.FILES['library-file'])                
                return redirect('library_list')
            
            elif name == '' and 'library-file' in request.FILES:
                message = _('You must enter a name for the library')
                
            elif name != '' and not 'library-file' in request.FILES:
                message = _('You must select a file')
                
            elif name == '' and not 'library-file' in request.FILES:
                message = _('You must enter a name for the library and select a file')
                
            return render(request, 'library_import.html', {'message': message})
        
        except Exception as e:
            message = str(e)
            if message != "Error nombre":
                logger.exception('library_import: error al importar la biblioteca %s', name)
            if (message == "Error nombre"):
                message = _('There is already a library with that name')
            return render(request, 'library_import.html', {'message': message})
    
    else:   
        return render(request, 'library_import.html', {})
    

@login_required()
@staff_required
def library_export(request, library_id):
    library = Library.objects.get(id=library_id)
    library_rules = LibraryRule.objects.filter(library_id=library.id)
    
    try:
        # compat=1: símbolos avanzados como clásicos, para versiones anteriores de gvSIG Online
        compat = request.GET.get('compat') == '1'
        response = services_library.export_library(library, library_rules, compat=compat)
        return response
        
    except Exception as e:
        logger.exception(str(e))
        return HttpResponse(json.dumps({'message':str(e)}, indent=4), content_type='application/json')
    
    

@login_required()
@staff_required
def get_ramps_from_folder(request):      
    if request.method == 'POST':  
        folder_id = request.POST.get('folder_id')
        colorramps = ColorRamp.objects.filter(color_ramp_folder_id=int(folder_id))
        
        lib_folds = []
        for colorramp in colorramps:
            lib_folds.append({
                "id": colorramp.id, 
                "name": colorramp.name, 
                'definition': json.loads(colorramp.definition)
            })
        
        response = {
            'color_ramps': lib_folds
        }
        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')
    
@login_required()
@staff_required
def get_folders_from_library(request):      
    if request.method == 'POST':  
        library_id = request.POST.get('library_id')
        library_folders = ColorRampFolder.objects.filter(color_ramp_library_id=int(library_id))
        
        lib_folds = []
        for library_folder in library_folders:
            lib_folds.append({"id": library_folder.id, "name": library_folder.name})
        
        response = {
            'library_folders': lib_folds
        }
        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')
    
@login_required()
@staff_required
def get_symbols_from_library(request):      
    if request.method == 'POST':  
        library_id = request.POST.get('library_id')
        library_rules = LibraryRule.objects.filter(library_id=int(library_id))
        rules = []
        for lr in library_rules:
            r = Rule.objects.get(id=lr.rule.id)
            symbolizers = []
            for s in Symbolizer.objects.filter(rule=r).order_by('order'):
                symbolizers.append(utils.symbolizer_to_json(s))
                
            rule = {
                'id': r.id,
                'name': r.name,
                'title': r.title,
                'abstract': '',
                'filter': '',
                'minscale': -1,
                'maxscale': -1,
                'order': 0,
                'symbolizers': symbolizers
            }
            rules.append(rule)
            
        response = {
            'rules': rules
        }
        return HttpResponse(json.dumps(response, indent=4), content_type='application/json')

    
@login_required()
@staff_required
@require_POST
def library_delete(request, library_id):
    lib = get_object_or_404(Library, id=library_id)
    library_rules = LibraryRule.objects.filter(library_id=library_id)
    # Los estilos de capa que importaron un símbolo apuntan a los ficheros de la biblioteca:
    # si se borrara su carpeta, esas capas pintarían cuadrados grises sin avisar.
    own_styles = list(library_rules.values_list('rule__style_id', flat=True))
    in_use = utils.styles_using_graphic(utils.library_folder_fragment(lib), exclude_style_ids=own_styles)
    if in_use.exists():
        message = _('The library cannot be deleted because its graphics are used by these styles: {styles}').format(
            styles='; '.join(utils.styles_usage_labels(in_use)))
        return HttpResponse(json.dumps({'success': False, 'message': message}), status=409,
                            content_type='application/json')

    gs = geographic_servers.get_instance().get_default_server()
    for lib_rule in library_rules:
        rule = Rule.objects.get(id=lib_rule.rule.id)

        try:
            gs.deleteStyle(rule.style.name)
        except Exception as e:
            logger.warning("Could not delete style %s from GeoServer: %s", rule.style.name, e)
        symbolizers = Symbolizer.objects.filter(rule_id=rule.id)
        for symbolizer in symbolizers:
            symbolizer.delete()
        
        rule.style.delete()
        rule.delete()
        lib_rule.delete()

    utils.delete_library_dir(lib)
    lib.delete()
    if library_rules:
        gs.reload_nodes()
    return redirect('library_list')


@login_required()
@staff_required
def symbol_add(request, library_id, symbol_type):
    if request.method == 'POST':
        data = request.POST['rule']
        json_rule = json.loads(data)     
    
        try:    
            if not 'name' in json_rule or json_rule['name'] == '' or not re.match("^[a-z0-9_]*$", json_rule['name']):
                message = _('You must enter a correct name for the symbol (without uppercases, whitespaces or other special characters)')
                return HttpResponse(json.dumps({'message':message, 'success': False}, indent=4), content_type='application/json')
            gs = geographic_servers.get_instance().get_default_server()
            try:
                if services_library.add_symbol(request, json_rule, library_id, symbol_type, gs):
                    gs.reload_nodes()
                    return HttpResponse(json.dumps({'success': True}, indent=4), content_type='application/json')
                else:
                    return HttpResponse(json.dumps({'success': False}, indent=4), content_type='application/json')
            
            except Exception as e:                
                error_message = str(e)  # Get the error message from the exception                                            
                return HttpResponse(json.dumps({'message': error_message, 'success': False}, indent=4), content_type='application/json')
          

        except Exception as e:
            message = str(e)
            return HttpResponse(json.dumps({'message':message, 'success': False}, indent=4), content_type='application/json')
 
    else: 
        gs = geographic_servers.get_instance().get_default_server()
        server = geographic_servers.get_instance().get_server_model(gs.id)
        wms_url = server.getWmsEndpoint(relative=True)
        response = {
            'library_id': library_id,
            'symbol_type': symbol_type,
            'preview_point_url': wms_url + '?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_point',
            'preview_line_url': wms_url + '?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_line',
            'preview_polygon_url': wms_url + '?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_polygon'
        }
        if symbol_type == 'ExternalGraphicSymbolizer':
            return render(request, 'external_graphic_add.html', response)
        
        else:
            return render(request, 'symbol_add.html', response)
    

@login_required()
@staff_required
def symbol_update(request, symbol_id):
    if request.method == 'POST':
        data = request.POST['rule']
        json_rule = json.loads(data)   
        
        rule = Rule.objects.get(id=int(symbol_id))
        library_rule = LibraryRule.objects.get(rule=rule)
        
        try:
            gs = geographic_servers.get_instance().get_default_server()
            if services_library.update_symbol(request, json_rule, rule, library_rule, gs):
                gs.reload_nodes()
                return HttpResponse(json.dumps({'library_id': library_rule.library.id, 'success': True}, indent=4), content_type='application/json')
            # antes no había respuesta (500 «didn't return an HttpResponse»)
            message = _('The symbol could not be saved in the map server')
            return HttpResponse(json.dumps({'message': message, 'success': False}, indent=4), content_type='application/json')
        
        except Exception as e:
            logger.exception('symbol_update: error al guardar el símbolo %s', symbol_id)
            message = str(e)
            return HttpResponse(json.dumps({'message':message, 'success': False}, indent=4), content_type='application/json')
        
    else:
        r = Rule.objects.get(id=int(symbol_id))
        s = Symbolizer.objects.filter(rule=r)[0]
        ftype = services_library.get_ftype(s)
            
        if ftype == 'ExternalGraphicSymbolizer':       
            response = {
                'rule': services_library.get_symbol(r, ftype)
            }
            return render(request, 'external_graphic_update.html', response)
        
        else:
            gs = geographic_servers.get_instance().get_default_server()
            server = geographic_servers.get_instance().get_server_model(gs.id)
            wms_url = server.getWmsEndpoint(relative=True)
            response = {
                'rule': services_library.get_symbol(r, ftype),
                'preview_point_url': wms_url + '?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_point',
                'preview_line_url': wms_url + '?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_line',
                'preview_polygon_url': wms_url + '?REQUEST=GetLegendGraphic&VERSION=1.0.0&FORMAT=image/png&WIDTH=20&HEIGHT=20&LAYER=preview_polygon'
            }
            return render(request, 'symbol_update.html', response)
    
@login_required()
@staff_required
def symbol_delete(request):

    if request.method == 'POST':
        symbol_id = request.POST.get('symbol_id')
             
        try:
            rule = Rule.objects.get(id=int(symbol_id))
            library_rule = LibraryRule.objects.get(rule=rule)
            library_id = library_rule.library.id
            gs = geographic_servers.get_instance().get_default_server()
            services_library.delete_symbol(rule, library_rule, gs)
            gs.reload_nodes()
            return HttpResponse(json.dumps({'library_id': library_id, 'success': True}, indent=4), content_type='application/json')
        
        except Exception as e:
            message = str(e)
            return HttpResponse(json.dumps({'message':message, 'success': False}, indent=4), content_type='application/json')
        
@csrf_exempt
def get_wfs_style(request):
    if request.method == 'POST':
        layer_name = request.POST['layer_name']
        layer_query_set = Layer.objects.filter(name=layer_name)
        layer = layer_query_set[0]
        if not service_utils.can_manage_layer(request, layer):
            return HttpResponse(json.dumps({'message': 'Not allowed', 'success': False}, indent=4), content_type='application/json')
             
        try:
            layerStyles = StyleLayer.objects.filter(layer=layer)
            for layerStyle in layerStyles:
                if layerStyle.style.is_default:
                    style_rules = Rule.objects.filter(style=layerStyle.style)
                    rule = style_rules[0]
                    symbolizers = Symbolizer.objects.filter(rule=rule).order_by('order')
                    sym = utils.symbolizer_to_json(symbolizers[0])
                    return HttpResponse(json.dumps({'style':sym, 'success': True}, indent=4), content_type='application/json')
                    
        except Exception as e:
            message = str(e)
            return HttpResponse(json.dumps({'message':message, 'success': False}, indent=4), content_type='application/json')


def get_ol_style(layer):
    try:
        layerStyles = StyleLayer.objects.filter(layer=layer)
        for layerStyle in layerStyles:
            if layerStyle.style.is_default:
                style_rules = Rule.objects.filter(style=layerStyle.style)
                rule = style_rules[0]
                symbolizers = Symbolizer.objects.filter(rule=rule).order_by('order')
                sym = utils.symbolizer_to_json(symbolizers[0])
                default_style = sym
                return default_style
                
    except Exception as e:
        return None
        


@login_required()
@staff_required
@require_GET
def geoserver_proxy_view(request):
    """
    Reenvía a GeoServer peticiones WMS/WFS de lectura de la previsualización (ver geoserver_proxy.py).

    - Sesión con contraseña (LDAP/local): con las credenciales del usuario; GeoServer aplica sus permisos.
    - Sesión de Keycloak: el token de la sesión caduca antes de que Django lo renueve, así que se comprueba
      en gvSIG que el usuario puede leer las capas pedidas y se pide con las credenciales de servicio.
    """
    extra_params = [(k, v) for k, v in request.GET.items() if k != 'url']
    try:
        absolute_url, params, gs, frontend_url = _resolve_proxy_target(request.GET.get('url'), extra_params)
        session = _preview_session(request, gs, params, request.GET.get('url'), frontend_url)
    except geoserver_proxy.ProxyNotAllowed as e:
        logger.warning('geoserver_proxy rechazado: %s', e)
        return HttpResponseForbidden()
    try:
        resp = geoserver_proxy.forward(session, absolute_url, params)
    except Exception:
        logger.exception('geoserver_proxy: error reenviando a %s', absolute_url)
        return HttpResponse(status=502)
    response = HttpResponse(resp.content, status=resp.status_code,
                            content_type=resp.headers.get('Content-Type', 'application/octet-stream'))
    response['Cache-Control'] = 'private, no-store'
    return response


def _resolve_proxy_target(url, extra_params):
    """(url interna, parámetros, servidor geográfico, frontend_url) del GeoServer al que va la petición."""
    for srv in Server.objects.all():
        if not srv.frontend_url:
            continue
        gs = geographic_servers.get_instance().get_server_by_id(srv.id)
        try:
            absolute_url, params = geoserver_proxy.resolve_target(
                url, extra_params, [(srv.frontend_url, getattr(gs, 'conf_url', None))])
        except geoserver_proxy.ProxyNotAllowed:
            continue
        return absolute_url, params, gs, srv.frontend_url
    raise geoserver_proxy.ProxyNotAllowed('servidor no permitido')


def _uses_service_credentials(request):
    """Sin contraseña en la sesión (Keycloak): las peticiones van con las credenciales de servicio."""
    return not request.session.get('password')


def _can_read_layer_fn(request):
    def can_read(workspace, name):
        layers = Layer.objects.filter(name=name).select_related('datastore__workspace')
        if workspace:
            layers = layers.filter(datastore__workspace__name=workspace)
        layers = list(layers)
        # Sin espacio de trabajo puede haber varias con el mismo nombre: tienen que poder leerse todas
        return bool(layers) and all(service_utils.can_read_layer(request.user, layer) for layer in layers)
    return can_read


def _service_session(gs):
    if not getattr(gs, 'user', None):
        raise geoserver_proxy.ProxyNotAllowed('el servidor no tiene credenciales de servicio')
    import requests as http_requests
    session = http_requests.Session()
    session.auth = (gs.user, gs.password)
    return session


def _preview_session(request, gs, params, url, frontend_url):
    """Sesión HTTP para pedir a GeoServer, validando la petición si va con credenciales de servicio."""
    if not _uses_service_credentials(request):
        return service_utils.getUserAuthSession(request)
    geoserver_proxy.check_service_request(params, geoserver_proxy.path_workspace(url, frontend_url),
                                          _can_read_layer_fn(request))
    return _service_session(gs)



@login_required()
@staff_required
@require_GET
def symbol_preview_view(request):
    """
    Vista previa de un simbolizador (o de los de una regla) con el SLD que se publica
    (symbol_preview.py). Parámetros: url (la URL de vista previa del editor), symbolizers
    (JSON [{type, json}]), width y height opcionales.

    - La leyenda (GetLegendGraphic) se pide como en geoserver_proxy_view: con las credenciales de la
      sesión si tiene contraseña; con Keycloak, con las de servicio tras comprobar los permisos en gvSIG.
    - El GetMap de las líneas con decoraciones (sobre una línea quebrada) se pide con las credenciales
      de servicio del servidor: solo afecta a las capas técnicas preview:preview_* (datos sintéticos)
      con un SLD normalizado, y el token OIDC guardado en la sesión puede haber caducado.
    """
    candidates = []
    for srv in Server.objects.all():
        if not srv.frontend_url:
            continue
        gs = geographic_servers.get_instance().get_server_by_id(srv.id)
        candidates.append((srv.frontend_url, getattr(gs, 'conf_url', None), gs))
    # La URL de vista previa del editor sale de la plantilla escapada como HTML ("{{ preview_url }}"
    # -> &amp;): en un <img src> el navegador lo deshace, aquí llega tal cual.
    url = html.unescape(request.GET.get('url') or '')
    target = None
    try:
        for frontend_url, internal_url, gs in candidates:
            try:
                absolute_url, params = geoserver_proxy.resolve_target(
                    url, [('SERVICE', 'WMS')], [(frontend_url, internal_url)])
            except geoserver_proxy.ProxyNotAllowed:
                continue
            target = (absolute_url, params, gs, frontend_url)
            break
        if target is None:
            raise geoserver_proxy.ProxyNotAllowed('servidor no permitido')
        absolute_url, params, gs, frontend_url = target
        instances = symbol_preview.parse_symbolizers(request.GET.get('symbolizers'))
        attempts = symbol_preview.requests_for(params, instances, request.GET.get('width'),
                                               request.GET.get('height'))
    except (geoserver_proxy.ProxyNotAllowed, symbol_preview.PreviewError) as e:
        logger.warning('symbol_preview rechazado: %s', e)
        return HttpResponseForbidden()
    service_session = None
    if getattr(gs, 'user', None):
        service_session = _service_session(gs)
    if _uses_service_credentials(request):
        # Keycloak: la leyenda tampoco puede ir con el token de la sesión (caduca); solo capas que pueda leer
        try:
            geoserver_proxy.check_service_request(params, geoserver_proxy.path_workspace(url, frontend_url),
                                                  _can_read_layer_fn(request))
        except geoserver_proxy.ProxyNotAllowed as e:
            logger.warning('symbol_preview rechazado: %s', e)
            return HttpResponseForbidden()
        if service_session is None:
            return HttpResponse(status=502)
        user_session = service_session
    else:
        user_session = service_utils.getUserAuthSession(request)
    last = None
    for query, is_map in attempts:
        session = service_session if (is_map and service_session is not None) else user_session
        try:
            # por POST: con las cabeceras de la sesión, un SLD_BODY grande supera el límite de Tomcat en GET
            last = geoserver_proxy.forward_form(session, absolute_url, query)
        except Exception:
            logger.exception('symbol_preview: error pidiendo la vista previa a %s', absolute_url)
            continue
        if last.status_code == 200 and last.headers.get('Content-Type', '').startswith('image/'):
            response = HttpResponse(last.content, content_type=last.headers.get('Content-Type'))
            response['Cache-Control'] = 'private, max-age=300'
            return response
        logger.warning('symbol_preview: %s sin imagen (HTTP %s, %s)', 'GetMap' if is_map else 'leyenda',
                       last.status_code, last.headers.get('Content-Type', ''))
    if last is None:
        return HttpResponse(status=502)
    return HttpResponse(status=502)
