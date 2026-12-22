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

@author: Nacho Brodin <nbrodin@scolab.es>
'''
import base64
import json
import math
import os

from rest_framework import serializers

from django.contrib.auth.models import User
from gvsigol_core.models import Project, ProjectLayerGroup, Application
from gvsigol_plugin_projectapi import util
from gvsigol_services.models import LayerGroup, Layer, Server
from gvsigol_symbology.models import StyleLayer
from gvsigol import settings
from datetime import datetime
import time
from gvsigol_services import utils as services_utils
from gvsigol_services import detailed_info as detailed_info_utils
from django.utils import timezone
from psycopg2 import sql as sqlbuilder
from pyproj import Proj, transform
import logging
import ast
from gvsigol_services import views as serviceviews
from gvsigol_core import utils as coreutils
from operator import itemgetter

#logging.basicConfig()
logger = logging.getLogger(__name__)

class LayerSerializer(serializers.ModelSerializer):
    icon = serializers.SerializerMethodField('get_layer_icon')
    last_change = serializers.SerializerMethodField('get_last_change_')
    external_url = serializers.SerializerMethodField('get_external_url_')
    external_layers = serializers.SerializerMethodField('get_external_layers_')
    image_type = serializers.SerializerMethodField('get_image_type_')
    external_tilematrixset = serializers.SerializerMethodField('get_external_tilematrixset_')
    workspace = serializers.SerializerMethodField('get_layer_workspace_')
    writable = serializers.SerializerMethodField('is_writable')
    can_use_calculated_fields = serializers.SerializerMethodField('can_use_calculated_fields_')
    can_edit_style = serializers.SerializerMethodField('can_edit_style_')
    is_view = serializers.SerializerMethodField('get_is_view')
    has_history = serializers.SerializerMethodField('get_has_history')
    public = serializers.SerializerMethodField('is_public')
    service_version = serializers.SerializerMethodField('get_external_service_version')
    description = serializers.SerializerMethodField('get_description_')
    wms_url = serializers.SerializerMethodField('get_wms_url_')
    wfs_url = serializers.SerializerMethodField('get_wfs_url_')
    wcs_url = serializers.SerializerMethodField('get_wcs_url_')
    cache_url = serializers.SerializerMethodField('get_cache_url_')
    tms_url = serializers.SerializerMethodField('get_tms_url_')
    legend_url = serializers.SerializerMethodField('get_legend_url_')
    styles = serializers.SerializerMethodField('get_styles_')
    baselayer = serializers.SerializerMethodField('get_baselayer_')
    default_baselayer = serializers.SerializerMethodField('get_default_baselayer_')
    order = serializers.SerializerMethodField('get_order_')
    external_params = serializers.SerializerMethodField('get_external_params_')
    featureapi_endpoint = serializers.SerializerMethodField('get_featureapi_endpoint_')
    has_geometry = serializers.SerializerMethodField('get_has_geometry')
    metadata = serializers.SerializerMethodField('get_metadata_')
    metadata_url = serializers.SerializerMethodField('get_metadata_url_')
    # Información detallada: solo activada si tiene contenido real, HTML limpio y ficha estructurada
    detailed_info_enabled = serializers.SerializerMethodField('get_detailed_info_enabled_')
    detailed_info_html = serializers.SerializerMethodField('get_detailed_info_html_')
    detailed_info = serializers.SerializerMethodField('get_detailed_info_')

    def _detailed_info(self, obj):
        cache = self.__dict__.setdefault('_detailed_info_cache', {})
        if obj.pk not in cache:
            cache[obj.pk] = detailed_info_utils.viewer_payload(obj, self.context.get('lang'))
        return cache[obj.pk]

    def get_detailed_info_enabled_(self, obj):
        return self._detailed_info(obj)['enabled']

    def get_detailed_info_html_(self, obj):
        return self._detailed_info(obj)['html']

    def get_detailed_info_(self, obj):
        return self._detailed_info(obj)['sheet']

    def get_metadata_(self, obj):
        from gvsigol_core import utils as core_utils
        return core_utils.get_layer_metadata_uuid(obj) or ''

    def get_metadata_url_(self, obj):
        from gvsigol_core import utils as core_utils
        metadata_uuid = core_utils.get_layer_metadata_uuid(obj)
        if not metadata_uuid:
            return ''
        request = self.context.get('request')
        lang = self.context.get('lang')
        if request:
            return core_utils.get_catalog_url_from_uuid(request, metadata_uuid, lang=lang)
        try:
            from gvsigol_plugin_catalog import settings as catalog_settings
            return catalog_settings.CATALOG_BASE_URL + catalog_settings.CATALOG_EDITOR_PATH + '#/metadata/' + metadata_uuid
        except Exception:
            return ''

    def _absolute_custom_legend_url(self, url):
        if not url:
            return url
        if url.startswith('http://') or url.startswith('https://'):
            return url
        return settings.BASE_URL.rstrip('/') + '/' + url.lstrip('/')

    def _custom_legend_payload(self, url):
        if not url:
            return url
        local_path = None
        if url.startswith(settings.MEDIA_URL):
            local_path = os.path.join(settings.MEDIA_ROOT, url.replace(settings.MEDIA_URL, '').lstrip('/'))
        elif url.startswith('/media/'):
            local_path = os.path.join(settings.MEDIA_ROOT, url.replace('/media/', '').lstrip('/'))

        if local_path and os.path.exists(local_path):
            with open(local_path, 'rb') as legend_file:
                encoded = base64.b64encode(legend_file.read()).decode('ascii')
            return f'data:image/png;base64,{encoded}'

        return self._absolute_custom_legend_url(url)

    def get_field_group(self, form_groups, lang):
        field_group = {}
        grouporder = 0
        if form_groups:
            for group in form_groups:
                fieldorder = 0
                for field in group['fields']:
                    prop_title = 'title-' + lang
                    if prop_title in group and group[prop_title] != '':
                        title = group[prop_title]
                    else:
                        title = group['name']
                    field_group[field] = {'groupname': title, 'grouporder': grouporder, 'fieldorder': fieldorder}
                    fieldorder = fieldorder + 1
                grouporder = grouporder + 1
        return field_group

    def add_fields_to_description(self, result, layer, lang):
        fields = None
        form_groups = None
        try:
            if(layer.conf):
                conf = ast.literal_eval(layer.conf)
                fields = conf.get('fields', [])
                form_groups = conf.get('form_groups', [])
        except Exception:
            return

        translations_dict = {}
        if layer.conf:
            try:
                conf_dict = ast.literal_eval(layer.conf)
                fields_conf = conf_dict.get('fields', [])
                for field_conf in fields_conf:
                    field_name = field_conf.get('name')
                    if field_name:
                        translation_key = f'title-{lang}'
                        translations_dict[field_name] = field_conf.get(translation_key, field_name)
            except Exception:
                pass

        try:
            # Derive the PK set directly from the already-queried describe_feature_type
            # result (which now includes is_pk thanks to pk_info=True).  This avoids a
            # second DB round-trip and is immune to stale source_name values that can
            # occur in older cloned layers.
            pks_set = {f['name'] for f in result['fields'] if f.get('is_pk')}

            # Fallback: if describe_feature_type did not return is_pk (older code path
            # or non-PostGIS layer), query the DB as before.
            if not pks_set:
                try:
                    i, table, schema = services_utils.get_db_connect_from_layer(layer)
                    with i as con:
                        pks_from_db = con.get_pk_columns(table, schema=schema)
                    pks_set = set(pks_from_db) if pks_from_db else set()
                except Exception:
                    pks_set = set()

            field_group = self.get_field_group(form_groups, lang)

            fields_dict = {field['name']: field for field in result['fields']}
            fields_conf_dict = {field_conf['name']: field_conf for field_conf in fields} if fields else {}

            ordered_field_names = []
            if form_groups:
                for group in form_groups:
                    if 'fields' in group:
                        ordered_field_names.extend(group['fields'])
            
            if not ordered_field_names:
                ordered_field_names = list(fields_dict.keys())
            
            # añade los campos de la BD que no están en ningún grupo del formulario:
            # tanto los que no están en conf (geometría, ogc_fid) como los añadidos
            # después de crear los grupos (p.ej. atributos calculados)
            already_ordered = set(ordered_field_names)
            ordered_field_names.extend([f for f in fields_dict if f not in already_ordered])

            enumeration_fields = []
            for field_name in ordered_field_names:
                if field_name in fields_dict and fields_dict[field_name]['type'].endswith('enumeration'):
                    enumeration_fields.append(field_name)         

            enumeration_data = {}
            if enumeration_fields:
                try:
                    from gvsigol_services.models import LayerFieldEnumeration
                    layer_field_enums = LayerFieldEnumeration.objects.filter(
                        layer=layer, 
                        field__in=enumeration_fields
                    ).select_related('enumeration').only('field', 'enumeration__show_first_value')
                    
                    for lfe in layer_field_enums:
                        enumeration_data[lfe.field] = lfe.enumeration.show_first_value
                except Exception:
                    pass
            
            ordered_fields = []
            for index, field_name in enumerate(ordered_field_names):
                if field_name not in fields_dict:
                    continue
                    
                field = fields_dict[field_name].copy() 
                field['order'] = index
                
                if field_name in fields_conf_dict:
                    field_conf = fields_conf_dict[field_name]
                    field.update({
                        'mandatory': field_conf.get('mandatory', False),
                        'editable': field_conf.get('editable', True),
                        'visible': field_conf.get('visible', True),
                        'editableactive': field_conf.get('editableactive', True),
                        'infovisible': field_conf.get('infovisible', True)
                    })
                    if field_conf.get('unit'):
                        field['unit'] = field_conf['unit']
                    if field_conf.get('dimension'):
                        field['dimension'] = field_conf['dimension']
                    if field_conf.get('calculated_formula'):
                        field['calculated_formula'] = field_conf['calculated_formula']
                    if field_conf.get('calculated_sources'):
                        field['calculated_sources'] = field_conf['calculated_sources']
                    if field_conf.get('calculated_base'):
                        field['calculated_base'] = field_conf['calculated_base']
                    if field_conf.get('calculated_sources') is not None:
                        field['calculated_sources'] = field_conf['calculated_sources']
                    if field_conf.get('calculated_base'):
                        field['calculated_base'] = field_conf['calculated_base']
                
                field['pk'] = 'YES' if field_name in pks_set else 'NO'
                field['translate'] = translations_dict.get(field_name, field_name)
                
                if field['type'].endswith('enumeration'):
                    items = services_utils.get_enum_item_list(layer, field_name)
                    field['values'] = [item.name for item in items]
                    field['show_first_value'] = enumeration_data.get(field_name, False)
            
                if field_name in field_group:
                    field.update({
                        'groupname': field_group[field_name]['groupname'],
                        'grouporder': field_group[field_name]['grouporder'],
                        'fieldorder': field_group[field_name]['fieldorder']
                    })
                
                ordered_fields.append(field)
            
            result['fields'] = ordered_fields
            return result

        except Exception:
            return

    def get_description_(self, obj):
        if obj.datastore:
            result = serviceviews.describe_feature_type(obj.name, obj.datastore.workspace.name)
            result = self.add_fields_to_description(result, obj, self.context['lang'])
            return result

    def is_writable(self, obj):
        try:
            if(obj.external):
                return False
            
            # Verificar si es una vista o vista materializada de PostgreSQL - no son editables
            if obj.type == 'v_PostGIS' and obj.datastore:
                try:
                    i, params = obj.datastore.get_db_connection()
                    schema = params.get('schema', 'public')
                    table_name = obj.source_name if obj.source_name else obj.name
                    with i as con:
                        if con.is_view(schema, table_name) or con.is_materialized_view(schema, table_name):
                            return False
                except Exception:
                    pass
            
            if self.context.get('request'):
                return services_utils.can_write_layer(self.context['request'], obj, user_profile=self.context.get('user_profile'))
            else:
                return False
        except Exception:
            return False

    def get_has_history(self, obj):
        """
        La capa tiene activo el histórico de cambios (gvsigol_services.layer_history).
        El visor solo ofrece «Historial» si además la capa es editable para el usuario.
        """
        try:
            if obj.type != 'v_PostGIS':
                return False
            from gvsigol_services.layer_history import is_history_active
            return is_history_active(obj)
        except Exception:
            return False

    def can_use_calculated_fields_(self, obj):
        """
        Indica si el usuario puede usar la calculadora de atributos sobre la
        capa. Requiere el flag activo en la capa y permisos de escritura, así
        que ser staff por sí solo no basta.
        """
        try:
            request = self.context.get('request')
            if not request:
                return False
            return services_utils.can_use_calculated_fields(request, obj)
        except Exception:
            return False

    def can_edit_style_(self, obj):
        """
        Indica si el usuario puede editar la simbología de la capa desde el visor: los mismos
        permisos que gvsigol_symbology (staff y gestor de la capa). Los roles se piden una sola
        vez por petición. Con un core sin editor del visor devuelve False.
        """
        try:
            request = self.context.get('request')
            if not request:
                return False
            try:
                from gvsigol_symbology import editor_service
            except ImportError:
                return False
            return editor_service.can_edit_style_cached(request, obj)
        except Exception:
            logger.exception('Error calculando can_edit_style de la capa %s', getattr(obj, 'id', None))
            return False

    def get_is_view(self, obj):
        """
        Determina si la capa proviene de una vista o vista materializada de PostgreSQL
        """
        try:
            if obj.type == 'v_PostGIS' and obj.datastore:
                i, params = obj.datastore.get_db_connection()
                schema = params.get('schema', 'public')
                table_name = obj.source_name if obj.source_name else obj.name
                with i as con:
                    return con.is_view(schema, table_name) or con.is_materialized_view(schema, table_name)
        except Exception:
            pass
        return False

    def get_has_geometry(self, obj):
        """
        False when the PostGIS table has no geometry column.

        Import stores the flag in external_params. Publishing a table from the
        admin or from ETL does not, so the viewer must look at the table itself.
        """
        try:
            stored = json.loads(obj.external_params or '{}')
            if isinstance(stored, dict) and 'has_geometry' in stored:
                return bool(stored.get('has_geometry'))
        except Exception:
            pass
        if getattr(obj, 'type', None) != 'v_PostGIS' or not obj.datastore:
            return True
        try:
            introspect, conn_params = obj.datastore.get_db_connection()
            schema = (conn_params or {}).get('schema') or obj.datastore.get_schema_name() or 'public'
            table_name = obj.source_name if obj.source_name else obj.name
            with introspect as con:
                con.cursor.execute(
                    """
                    SELECT 1
                    FROM information_schema.columns
                    WHERE table_schema = %s
                      AND table_name = %s
                      AND udt_name IN ('geometry', 'geography')
                    LIMIT 1
                    """,
                    [schema, table_name],
                )
                return con.cursor.fetchone() is not None
        except Exception:
            logger.exception('Error checking has_geometry for layer %s', getattr(obj, 'id', None))
            return True

    def is_public(self, obj):
        try:
            if(obj.public):
                return True  
            else:
                return False

        except Exception:
            return False

    def get_layer_workspace_(self, obj):
        try:
            #layer = Layer.objects.get(id=obj.id)
            if obj.datastore and obj.datastore.workspace:
                return obj.datastore.workspace.name
        except Exception:
            pass

    def get_external_tilematrixset_(self, obj):
        try:
            params = json.loads(obj.external_params)
            return params['matrixset']
        except Exception:
            pass
    def get_external_service_version(self, obj):
        try:
            params = json.loads(obj.external_params)
            return params['version']
        except Exception:
            pass
    def get_external_url_(self, obj):
        try:
            params = json.loads(obj.external_params)
            return params['url']
        except Exception:
            pass

    def get_external_layers_(self, obj):
        try:
            params = json.loads(obj.external_params)
            return params['layers']
        except Exception:
            pass

    def get_image_type_(self, obj):
        try:
            params = json.loads(obj.external_params)
            return params['format']
        except Exception:
            pass

    def get_layer_icon(self, obj):
        _, url = services_utils.get_layer_img(obj.id, None)
        return url 

    def get_last_change_(self, obj):
        try:
            #Si hay muchas capas se abren y cierran constantemente conexiones a la bd lo que ralentiza. 
            #Almacenamos en un array las conexiones y al acabar las consultas se cierran
            #De esta forma solo se abre una por datastore y no una por capa.
            if obj.datastore:
                con = self.root.instance.connections[obj.datastore.id]
                table = obj.source_name if obj.source_name else obj.name
                sql = "select max({date_col}) as max from {schema}.{table}"
                query = sqlbuilder.SQL(sql).format(
                    date_col=sqlbuilder.Identifier(settings.DATE_FIELD),
                    schema=sqlbuilder.Identifier(obj.datastore.name),
                    table=sqlbuilder.Identifier(table))
                con.cursor.execute(query, [])
                for r in con.cursor.fetchall():
                    return r[0]
        except Exception as e:
            pass
        return datetime(2000, 1, 1)

    def get_wms_url_(self, obj):
        try:
            workspace = obj.datastore.workspace
            url = workspace.wms_endpoint.replace(settings.BASE_URL, '')
            return url

        except Exception:
            pass

    def get_wfs_url_(self, obj):
        try:
            workspace = obj.datastore.workspace
            url = workspace.wfs_endpoint.replace(settings.BASE_URL, '')
            return url

        except Exception:
            pass

    def get_wcs_url_(self, obj):
        # Only coverages (c_*) are served through WCS; the viewer needs it to offer GeoTIFF download.
        try:
            if not (obj.type or '').startswith('c_'):
                return None
            workspace = obj.datastore.workspace
            if not workspace.wcs_endpoint:
                return None
            return workspace.wcs_endpoint.replace(settings.BASE_URL, '')
        except Exception:
            return None

    def get_legend_url_(self, obj):
        try:
            for stllyr in StyleLayer.objects.filter(layer_id=obj.id).select_related('style'):
                stl = stllyr.style
                if stl.is_default and not stl.name.endswith('__tmp') and stl.has_custom_legend and stl.custom_legend_url:
                    return self._custom_legend_payload(stl.custom_legend_url)
            workspace = obj.datastore.workspace
            url = workspace.wms_endpoint.replace(settings.BASE_URL, '') + '?SERVICE=WMS&VERSION=1.1.1&layer=' + obj.name + '&REQUEST=getlegendgraphic&FORMAT=image/png&LEGEND_OPTIONS=forceLabels:on'
            return url

        except Exception:
            pass

    @staticmethod
    def _rule_scales_by_style(style_ids):
        """(minscale, maxscale) de las reglas de cada estilo, en una sola consulta.
        Si falla, {}: los estilos salen sin scale_range (sin límite en el visor, como antes)."""
        rule_scales = {}
        try:
            from gvsigol_symbology.models import Rule
            for style_id, minscale, maxscale in Rule.objects.filter(
                    style_id__in=style_ids).values_list('style_id', 'minscale', 'maxscale'):
                rule_scales.setdefault(style_id, []).append((minscale, maxscale))
        except Exception:
            return {}
        return rule_scales

    @staticmethod
    def _style_scale_range(style_type, rule_scales):
        try:
            from gvsigol_symbology.scale_range import style_scale_range
            return style_scale_range(style_type, rule_scales)
        except Exception:
            return None

    def get_styles_(self, obj):
        styles = []
        try:
            # Por orden de creación, como en la administración
            stllyrs = list(StyleLayer.objects.filter(layer_id=obj.id).select_related('style').order_by('style_id'))
            # Rango de escalas en que dibuja cada estilo: el visor no pide teselas fuera de él
            # (gvsigol_symbology/scale_range.py; sin el campo, sin límite)
            rule_scales = self._rule_scales_by_style([s.style_id for s in stllyrs])
            for stllyr in stllyrs:
                stl = stllyr.style
                if not stl.name.endswith('__tmp'):
                    styles.append({
                        'name': stl.name,
                        'title': stl.title,
                        'is_default': stl.is_default,
                        'type': stl.type,
                        'has_custom_legend': stl.has_custom_legend,
                        # data URI for in-browser display (avoids auth/CORS on <img>)
                        'custom_legend_url': self._custom_legend_payload(stl.custom_legend_url),
                        # absolute HTTP URL for MapFish Print (must be fetchable server-side)
                        'custom_legend_http_url': self._absolute_custom_legend_url(stl.custom_legend_url) if stl.has_custom_legend else None,
                        'scale_range': self._style_scale_range(stl.type, rule_scales.get(stl.id, [])),
                    })
                    if stl.type == 'AG':
                        # Agrupación por áreas: el visor pinta las coropletas con esta configuración
                        from gvsigol_symbology import area_aggregation
                        styles[-1]['aggregation'] = area_aggregation.load(stl)
                    elif stl.type == 'MS':
                        # Coropletas multiescala: mismo pintado en el visor (config con kind 'multiscale')
                        from gvsigol_symbology import multiscale
                        styles[-1]['aggregation'] = multiscale.load(stl)
        except Exception:
            pass
        return styles

    def get_cache_url_(self, obj):
        try:
            workspace = obj.datastore.workspace
            url = workspace.wms_endpoint.replace(settings.BASE_URL, '')
            if obj.cached:
                if workspace.wmts_endpoint and workspace.wmts_endpoint.__len__() > 0:
                    url = workspace.wmts_endpoint.replace(settings.BASE_URL, '')
                else:
                    url = workspace.cache_endpoint.replace(settings.BASE_URL, '')
            return url

        except Exception:
            pass

    def get_tms_url_(self, obj):
        """
        Devuelve la URL base TMS de vector tiles (MVT) si la capa tiene vector_tile habilitado.
        La URL devuelta es solo hasta /1.0.0, el resto se añade desde el front.
        La restricción de proyección se gestiona en el front (hasta que se actualice OpenLayers).
        """
        try:
            if not obj.vector_tile:
                return None
            
            # Solo para capas vectoriales internas
            if obj.external or not obj.datastore:
                return None
            
            if not obj.datastore.type.startswith('v_'):
                return None
            
            workspace = obj.datastore.workspace
            # URL base TMS: /geoserver/gwc/service/tms/1.0.0
            tms_url = workspace.wms_endpoint.replace('/wms', '/gwc/service/tms/1.0.0')
            tms_url = tms_url.replace(settings.BASE_URL, '')
            return tms_url

        except Exception:
            pass
        return None

    def get_baselayer_ (self, obj):
        baselayer = False
        project_group = ProjectLayerGroup.objects.filter(layer_group=obj.layer_group, project=self.context['projectid']) 
        for i in project_group:
            if i.baselayer_group:
                return True
                    

        return False
    
    def get_default_baselayer_ (self, obj):
        project_group = ProjectLayerGroup.objects.filter(layer_group=obj.layer_group, project=self.context['projectid'])
        for i in project_group:
            if i.baselayer_group:
                if obj.id == i.default_baselayer:
                    return True

        return False

    def get_order_ (self, obj):
        project_group = ProjectLayerGroup.objects.filter(layer_group=obj.layer_group, project=self.context['projectid'])[0]
        project = Project.objects.get(id=project_group.project_id)
        if not project.toc_order:
            project.toc_order = "{}"
        toc = json.loads(project.toc_order)

        group_order = 0
        if toc.get(project_group.layer_group.name):
            group_order = toc.get(project_group.layer_group.name).get('order')

        order = group_order + obj.order
        return order

    def get_external_params_ (self, obj):
        external_params = {}
        if obj.external_params:
            external_params = json.loads(obj.external_params)
        
        if 'capabilities' in external_params:
            external_params.pop('capabilities')

        include_gwc_wmts = (
            obj.external
            and obj.type == 'WMS'
            and obj.cached
            and 'wmts_options' in external_params
        )

        if obj.external:
            if 'wmts_options' in external_params and not include_gwc_wmts:
                external_params.pop('wmts_options')
            if include_gwc_wmts:
                try:
                    project_crs = Project.objects.get(id=self.context['projectid']).viewer_default_crs
                    external_params['wmts_options'] = services_utils.wmts_options_for_openlayers(
                        external_params['wmts_options'],
                        external_params.get('format'),
                        projection=project_crs,
                        gwc_cached=True,
                    )
                except Exception:
                    logger.exception(
                        'wmts_options_for_openlayers failed for external cached WMS layer id=%s',
                        obj.id,
                    )
        else:
            if 'wmts_options' in external_params:
                project_crs = Project.objects.get(id=self.context['projectid']).viewer_default_crs
                layer_styles = []
                for stllyr in StyleLayer.objects.filter(layer_id=obj.id).select_related('style'):
                    stl = stllyr.style
                    if not stl.name.endswith('__tmp'):
                        layer_styles.append({'name': stl.name, 'is_default': stl.is_default})
                external_params['wmts_options'] = services_utils.wmts_options_for_openlayers(
                    external_params['wmts_options'], projection=project_crs, layer_styles=layer_styles
                )
        if obj.external:
            # Tipos de capa externa aportados por plugins (p. ej. 3D Tiles): el plugin decide qué
            # parámetros ve el cliente (URL pública o protegida, estilo...). Sin plugins, no cambia nada.
            from gvsigol_services.external_layer_types import get_handler
            handler = get_handler(obj.type)
            if handler:
                try:
                    external_params = handler.serialize_params(obj, external_params, self.context)
                except Exception:
                    logger.exception('serialize_params failed for external layer id=%s type=%s', obj.id, obj.type)
            # Capas del catálogo de mapas base: nombre, atribución y miniatura para el visor.
            # Con un core sin el catálogo (gvsigol_services.basemap_catalog) no cambia nada.
            try:
                from gvsigol_services.basemap_catalog import enrich_external_params
            except ImportError:
                enrich_external_params = None
            if enrich_external_params is not None:
                external_params = enrich_external_params(external_params)
        return external_params
    
    def get_featureapi_endpoint_(self, obj):
        try:
            return obj.featureapi_endpoint

        except Exception:
            pass
        
    class Meta:
        model = Layer
        fields = ['id', 'name', 'title', 'abstract', 'type', 'visible', 'queryable', 'cached', 'single_image', 'real_time', 'update_interval', 'vector_tile', 'created_by', 'thumbnail', 'layer_group_id', 'icon', 'last_change', 'latlong_extent', 'native_extent', 'native_srs', 'external_layers', 'external_url', 'external_tilematrixset', 'workspace', 'image_type', 'writable', 'is_view', 'has_history', 'has_geometry', 'public', 'external', 'service_version', 'description', 'wms_url', 'wfs_url', 'wcs_url', 'cache_url', 'tms_url', 'legend_url', 'styles', 'baselayer', 'default_baselayer', 'order', 'external_params', 'featureapi_endpoint', 'time_enabled', 'allow_download', 'allow_calculated_fields', 'can_use_calculated_fields', 'can_edit_style', 'detailed_info_button_title' ,'detailed_info_enabled' ,'detailed_info_html', 'detailed_info', 'metadata', 'metadata_url']


def _compute_allows_getmap(layers_qs):
    """True when all layers are internal and belong to the same GeoServer instance."""
    allows_getmap = True
    servers_list = []
    for layer in layers_qs:
        if layer.external:
            allows_getmap = False
        elif layer.datastore and layer.datastore.workspace:
            servers_list.append(layer.datastore.workspace.server.name)
        else:
            allows_getmap = False
    if allows_getmap and len(servers_list) > 0:
        allows_getmap = all(elem == servers_list[0] for elem in servers_list)
    return allows_getmap


def _selectable_by_project(project_id):
    if not project_id:
        return {}
    rows = ProjectLayerGroup.objects.filter(project_id=project_id).values_list(
        'layer_group_id', 'selectable', 'baselayer_group'
    )
    return {
        layer_group_id: bool(selectable) and not baselayer
        for layer_group_id, selectable, baselayer in rows
    }


def _get_group_server_endpoints(group):
    try:
        server = Server.objects.get(id=group.server_id)
        return {
            'wms_url': server.getWmsEndpoint(relative=True),
            'wfs_url': server.getWfsEndpoint(relative=True),
            'cache_url': server.getCacheEndpoint(relative=True),
        }
    except Exception:
        return {'wms_url': None, 'wfs_url': None, 'cache_url': None}


class LayerGroupSerializer(serializers.ModelSerializer):
    layers = serializers.SerializerMethodField('get_layers_')
    order = serializers.SerializerMethodField('get_order_')
    allows_getmap = serializers.SerializerMethodField('get_allows_getmap_')
    selectable = serializers.SerializerMethodField('get_selectable_')
    wms_url = serializers.SerializerMethodField('get_wms_url_')
    wfs_url = serializers.SerializerMethodField('get_wfs_url_')
    cache_url = serializers.SerializerMethodField('get_cache_url_')

    def _get_readable_layers_queryset(self, obj):
        request = self.context['request']
        return util.get_layerread_by_user_and_group(
            request, obj.id, user_profile=self.context.get('user_profile')
        )

    def get_layers_(self, obj):
        request = self.context['request']
        username = self.context.get('user')
        lang = self.context['lang']
        projectid = self.context['projectid']
        queryset = self._get_readable_layers_queryset(obj).select_related('detailed_info_sheet').order_by("-order", "-id")
        context={'request': request, 'user': username, 'lang': lang, 'projectid': projectid, 'user_profile': self.context.get('user_profile')}
        serializer = LayerSerializer(queryset, many=True, context=context)
        return serializer.data

    def get_order_(self, obj):
        projectid = self.context['projectid']
        order = util.get_order_in_project(projectid, obj.name)
        return order

    def get_allows_getmap_(self, obj):
        return _compute_allows_getmap(self._get_readable_layers_queryset(obj))

    def get_selectable_(self, obj):
        return bool(self.context.get('selectable_by_group', {}).get(obj.id))

    def get_wms_url_(self, obj):
        return _get_group_server_endpoints(obj).get('wms_url')

    def get_wfs_url_(self, obj):
        return _get_group_server_endpoints(obj).get('wfs_url')

    def get_cache_url_(self, obj):
        return _get_group_server_endpoints(obj).get('cache_url')

    class Meta:
        model = LayerGroup
        fields = ['id', 'name', 'title', 'cached', 'created_by', 'visible', 'server_id', 'layers', 'order', 'allows_getmap', 'selectable', 'wms_url', 'wfs_url', 'cache_url']

class PublicLayerGroupSerializer(serializers.ModelSerializer):
    layers = serializers.SerializerMethodField('get_layers_')
    order = serializers.SerializerMethodField('get_order_')
    allows_getmap = serializers.SerializerMethodField('get_allows_getmap_')
    selectable = serializers.SerializerMethodField('get_selectable_')
    wms_url = serializers.SerializerMethodField('get_wms_url_')
    wfs_url = serializers.SerializerMethodField('get_wfs_url_')
    cache_url = serializers.SerializerMethodField('get_cache_url_')

    def _get_readable_layers_queryset(self, obj):
        return util.get_layerread_by_group(obj.id)

    def get_layers_(self, obj):
        lang = self.context['lang']
        projectid = self.context['projectid']
        queryset = self._get_readable_layers_queryset(obj).select_related('detailed_info_sheet').order_by("-order", "-id")
        serializer = LayerSerializer(queryset, many=True, context={'lang': lang, 'projectid': projectid})
        return serializer.data

    def get_order_(self, obj):
        projectid = self.context['projectid']
        order = util.get_order_in_project(projectid, obj.name)
        return order

    def get_allows_getmap_(self, obj):
        return _compute_allows_getmap(self._get_readable_layers_queryset(obj))

    def get_selectable_(self, obj):
        return bool(self.context.get('selectable_by_group', {}).get(obj.id))

    def get_wms_url_(self, obj):
        return _get_group_server_endpoints(obj).get('wms_url')

    def get_wfs_url_(self, obj):
        return _get_group_server_endpoints(obj).get('wfs_url')

    def get_cache_url_(self, obj):
        return _get_group_server_endpoints(obj).get('cache_url')

    class Meta:
        model = LayerGroup
        fields = ['id', 'name', 'title', 'cached', 'created_by', 'visible', 'server_id', 'layers', 'order', 'allows_getmap', 'selectable', 'wms_url', 'wfs_url', 'cache_url']


def _hidden_drawer_tabs(project):
    """
    Pestañas del panel lateral del visor ocultas en el proyecto (lista, p. ej. ["details"]).
    Con un core sin el campo (versiones anteriores) se devuelve [] = todas visibles.
    """
    try:
        from gvsigol_core.utils import get_hidden_drawer_tabs
    except ImportError:
        return []
    return get_hidden_drawer_tabs(project)


class InfoSerializer(serializers.ModelSerializer):
    #line1 = serializers.CharField(help_text='Field documentation!')
    image = serializers.SerializerMethodField('get_project_image')
    relative_image = serializers.SerializerMethodField('get_project_relative_image')
    base_layer_groups = serializers.SerializerMethodField('get_baselayer_groups')
    layer_groups = serializers.SerializerMethodField('get_project_layer_groups')
    default_baselayer = serializers.SerializerMethodField('get_default_baselayer_')
    gs_instances = serializers.SerializerMethodField('get_geoserver_instances')
    plugins = serializers.SerializerMethodField('get_plugins_')
    hidden_drawer_tabs = serializers.SerializerMethodField('get_hidden_drawer_tabs_')
    supported_crs = serializers.SerializerMethodField('get_supported_crs_')
    extent_array = serializers.SerializerMethodField('_get_extent')
    # «Restringir extensión» del proyecto: el visor SPA no deja salir de extent_array
    restrict_extent = serializers.BooleanField(source='restricted_extent', read_only=True)

    def get_project_layer_groups(self, obj):
        request = self.context['request']
        username = self.context.get('user')
        lang = self.context['lang']
        user_profile = self.context.get('user_profile')
        resultset = util.get_layergroups_by_user_and_project(request, obj.id, user_profile=user_profile)
        selectable_by_group = _selectable_by_project(obj.id)
        layer_groups = []
        for layer_group in resultset:
            layers = util.get_layerread_by_user_and_group(request, layer_group.id, user_profile=user_profile).order_by("-order", "-id")
            if layers.exists():
                context={'request': request, 'user': username, 'lang': lang, 'projectid': obj.id, 'user_profile': user_profile, 'selectable_by_group': selectable_by_group}
                serializer = LayerGroupSerializer(layer_group, context=context)
                layer_groups.append(serializer.data)
        
        ordered_layer_groups = sorted(layer_groups, key=itemgetter('order'), reverse=True)
        return ordered_layer_groups

    def get_project_image(self, obj):
        # FIXME: we should to consider HTTP_ORIGIN and ALLOWED_HOST_NAMES to build the URL
        # See gvsigol_core.utils.get_absolute_url method
        return settings.BASE_URL + obj.image_url

    def get_project_relative_image(self, obj):
        # FIXME: we should to consider HTTP_ORIGIN and ALLOWED_HOST_NAMES to build the URL
        # See gvsigol_core.utils.get_absolute_url method
        return obj.image_url

    def get_baselayer_groups(self, obj):
        queryset = ProjectLayerGroup.objects.filter(baselayer_group=True, project_id=obj.id)
        baselayer_group_ids = []
        for i in queryset:
            baselayer_group_ids.append(i.layer_group_id)
        return baselayer_group_ids

    def get_default_baselayer_ (self, obj):
        baselayer_group = ProjectLayerGroup.objects.filter(baselayer_group=True, project_id=obj.id)
        for i in baselayer_group:
            return i.default_baselayer

    def get_geoserver_instances (self, obj):
        request = self.context['request']
        lang = self.context['lang']
        resultset = util.get_layergroups_by_user_and_project(request, obj.id)
        instances = util.get_geoserver_instances(resultset)
        instances = list(dict.fromkeys(instances))
        return instances

    def get_plugins_ (self, obj):
        project_plugins = util.get_plugins(obj)
        return project_plugins

    def get_hidden_drawer_tabs_(self, obj):
        return _hidden_drawer_tabs(obj)

    def get_supported_crs_ (self, obj):
        supp_crs = coreutils.get_supported_crs()
        return supp_crs
    
    def _get_extent(self, obj):
        if obj.extent:
            extent = obj.extent.split(",")
            min_x = float(extent[0])
            min_y = float(extent[1])
            max_x = float(extent[2])
            max_y = float(extent[3])
            return [min_x, min_y , max_x , max_y]
        return None

    class Meta:
        model = Project
        fields = ['id', 'name', 'title', 'description', 'image', 'relative_image', 'center_lat', 'center_lon', 'zoom', 'extent', "extent_array", 'toc_mode', 'toc_order', 'created_by', 'is_public', 'baselayer_version', 'base_layer_groups', 'layer_groups', 'default_baselayer', 'gs_instances', 'plugins', 'supported_crs', 'expiration_date', 'viewer_default_crs', 'custom_overview', 'layer_overview', 'selectable_groups', 'hidden_drawer_tabs', 'restrict_extent']
        #fields = '__all__'


class PublicInfoSerializer(serializers.ModelSerializer):
    #line1 = serializers.CharField(help_text='Field documentation!')
    image = serializers.SerializerMethodField('get_project_image')
    relative_image = serializers.SerializerMethodField('get_project_relative_image')
    base_layer_groups = serializers.SerializerMethodField('get_baselayer_groups')
    layer_groups = serializers.SerializerMethodField('get_project_layer_groups')
    default_baselayer = serializers.SerializerMethodField('get_default_baselayer_')
    gs_instances = serializers.SerializerMethodField('get_geoserver_instances')
    plugins = serializers.SerializerMethodField('get_plugins_')
    hidden_drawer_tabs = serializers.SerializerMethodField('get_hidden_drawer_tabs_')
    supported_crs = serializers.SerializerMethodField('get_supported_crs_')
    # Como en InfoSerializer: extensión del proyecto y «Restringir extensión» para el visor SPA
    extent_array = serializers.SerializerMethodField('_get_extent')
    restrict_extent = serializers.BooleanField(source='restricted_extent', read_only=True)

    def _get_extent(self, obj):
        return InfoSerializer._get_extent(self, obj)

    def get_project_layer_groups(self, obj):
        lang = self.context['lang']
        resultset = util.get_layergroups_by_project(obj.id)
        selectable_by_group = _selectable_by_project(obj.id)
        layer_groups = []
        for layer_group in resultset:
            layers = util.get_layerread_by_group(layer_group.id).order_by("-order", "-id")
            if layers.exists():
                serializer = PublicLayerGroupSerializer(layer_group, context={'lang': lang, 'projectid': obj.id, 'selectable_by_group': selectable_by_group})
                layer_groups.append(serializer.data)

        ordered_layer_groups = sorted(layer_groups, key=itemgetter('order'), reverse=True)
        return ordered_layer_groups

    def get_project_image(self, obj):
        # FIXME: we should to consider HTTP_ORIGIN and ALLOWED_HOST_NAMES to build the URL
        # See gvsigol_core.utils.get_absolute_url method
        return settings.BASE_URL + obj.image_url

    def get_project_relative_image(self, obj):
        # FIXME: we should to consider HTTP_ORIGIN and ALLOWED_HOST_NAMES to build the URL
        # See gvsigol_core.utils.get_absolute_url method
        return obj.image_url

    def get_baselayer_groups(self, obj):
        queryset = ProjectLayerGroup.objects.filter(baselayer_group=True, project_id=obj.id)
        baselayer_group_ids = []
        for i in queryset:
            baselayer_group_ids.append(i.layer_group_id)
        return baselayer_group_ids

    def get_default_baselayer_ (self, obj):
        baselayer_group = ProjectLayerGroup.objects.filter(baselayer_group=True, project_id=obj.id)
        for i in baselayer_group:
            return i.default_baselayer

    def get_geoserver_instances (self, obj):
        resultset = util.get_layergroups_by_project(obj.id)
        instances = util.get_geoserver_instances(resultset)
        instances = list(dict.fromkeys(instances))
        return instances

    def get_plugins_ (self, obj):
        project_plugins = util.get_plugins(obj)
        return project_plugins

    def get_hidden_drawer_tabs_(self, obj):
        return _hidden_drawer_tabs(obj)

    def get_supported_crs_ (self, obj):
        supp_crs = coreutils.get_supported_crs()
        return supp_crs

    class Meta:
        model = Project
        fields = ['id', 'name', 'title', 'description', 'image', 'relative_image', 'center_lat', 'center_lon', 'zoom', 'extent', 'toc_mode', 'toc_order', 'created_by', 'is_public', 'baselayer_version', 'base_layer_groups', 'layer_groups', 'default_baselayer', 'gs_instances', 'plugins', 'supported_crs', 'expiration_date', 'viewer_default_crs', 'selectable_groups', 'hidden_drawer_tabs', 'extent_array', 'restrict_extent']
        #fields = '__all__'

class AppInfoSerializer(serializers.ModelSerializer):
    conf = serializers.SerializerMethodField('get_application_conf')
    image = serializers.SerializerMethodField('get_project_image')
    relative_image = serializers.SerializerMethodField('get_project_relative_image')

    def get_application_conf (self, obj):
        conf = json.loads(obj.conf)
        while isinstance(conf, str):
            conf = json.loads(obj.conf)

        return conf
    
    def get_project_image(self, obj):
        # FIXME: we should to consider HTTP_ORIGIN and ALLOWED_HOST_NAMES to build the URL
        # See gvsigol_core.utils.get_absolute_url method
        return settings.BASE_URL + obj.image_url

    def get_project_relative_image(self, obj):
        # FIXME: we should to consider HTTP_ORIGIN and ALLOWED_HOST_NAMES to build the URL
        # See gvsigol_core.utils.get_absolute_url method
        return obj.image_url

    class Meta:
        model = Application
        fields = ['conf', 'image', 'relative_image']
        

class LayerFieldFormatSerializer(serializers.ModelSerializer):
    """
    Serializer específico para devolver solo la información de formato de los campos de las capas
    """
    fields = serializers.SerializerMethodField('get_field_formats_')

    def get_field_formats_(self, obj):
        """
        Extrae solo la información de formatos de los campos desde el campo conf
        Solo incluye campos que tengan formato definido (no vacío)
        """
        fields_info = []
        try:
            if obj.conf:
                conf = ast.literal_eval(obj.conf)
                fields = conf.get('fields', [])
                
                for field in fields:
                    field_format = field.get('field_format', {})
                    if field_format and isinstance(field_format, dict) and field_format:
                        field_info = {
                            'name': field.get('name', ''),
                            'field_format': field_format
                        }
                        fields_info.append(field_info)
        except Exception:
            # Si hay error parseando conf, devolver lista vacía
            pass
        
        return fields_info

    class Meta:
        model = Layer
        fields = ['id', 'name', 'title', 'fields']
        


