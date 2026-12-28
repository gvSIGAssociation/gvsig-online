# -*- coding: utf-8 -*-
"""
Download application APIs: catalog of downloadable layers and preferred clip layers.
"""
import functools

from django.db.models import Q
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.pagination import PageNumberPagination

from gvsigol_core import utils as core_utils
from gvsigol_core.models import ProjectLayerGroup
from gvsigol_services.models import Layer, DownloadClipLayer
from gvsigol_services.download_clip import cached_polygon_layer_ids, polygon_layer_ids
from gvsigol_services.utils import (
    get_layerread_by_user, get_public_layers_query, localized_layer_abstract)


def _is_vector_layer(layer):
    layer_type = (layer.type or '').lower()
    return layer_type.startswith('v_')


def _is_raster_layer(layer):
    layer_type = (layer.type or '').lower()
    return layer_type.startswith('c_') or layer_type == 'c_geotiff'


def _workspace_for_layer(layer):
    if layer.datastore_id and layer.datastore and layer.datastore.workspace_id:
        return layer.datastore.workspace
    return None


def _ogc_urls(layer):
    workspace = _workspace_for_layer(layer)
    urls = {
        'wms_url': None,
        'wfs_url': None,
        'wcs_url': None,
    }
    if not workspace:
        return urls
    try:
        urls['wms_url'] = core_utils.get_wms_url(workspace)
    except Exception:
        pass
    if _is_vector_layer(layer):
        try:
            urls['wfs_url'] = core_utils.get_wfs_url(workspace)
        except Exception:
            pass
    if _is_raster_layer(layer):
        try:
            urls['wcs_url'] = core_utils.get_wcs_url(workspace)
        except Exception:
            pass
    return urls


def _thumbnail_url(layer, request):
    if not layer.thumbnail:
        return None
    try:
        url = layer.thumbnail.url
        if request and url and not url.startswith('http'):
            return request.build_absolute_uri(url)
        return url
    except Exception:
        return None


def _serialize_layer(layer, request=None, projects_map=None, polygon_ids=None):
    workspace = _workspace_for_layer(layer)
    datastore = layer.datastore
    layergroup = layer.layer_group
    urls = _ogc_urls(layer)
    projects = projects_map.get(layer.layer_group_id, []) if projects_map is not None else []

    kind = 'raster' if _is_raster_layer(layer) else ('vector' if _is_vector_layer(layer) else 'other')
    featureapi_endpoint = getattr(layer, 'featureapi_endpoint', None) or '/api/v1'
    return {
        'id': layer.id,
        'name': layer.name,
        'title': layer.title,
        'abstract': localized_layer_abstract(
            layer, getattr(request, 'query_params', {}).get('lang')),
        'type': layer.type,
        'kind': kind,
        'public': layer.public,
        'allow_download': layer.allow_download,
        'native_srs': layer.native_srs,
        'latlong_extent': layer.latlong_extent,
        'thumbnail': _thumbnail_url(layer, request),
        'qualified_name': layer.get_qualified_name() if workspace else layer.name,
        'workspace': {
            'id': workspace.id,
            'name': workspace.name,
            'description': workspace.description or '',
        } if workspace else None,
        'datastore': {
            'id': datastore.id,
            'name': datastore.name,
            'description': datastore.description or '',
        } if datastore else None,
        'layergroup': {
            'id': layergroup.id,
            'name': layergroup.name,
            'title': layergroup.title or layergroup.name,
        } if layergroup else None,
        'projects': projects,
        'wms_url': urls['wms_url'],
        'wfs_url': urls['wfs_url'],
        'wcs_url': urls['wcs_url'],
        'featureapi_endpoint': featureapi_endpoint,
        # Polygon layers can be used as download clip ("Otras capas").
        'is_polygon': layer.id in polygon_ids if polygon_ids is not None else None,
    }


def _visible_project_ids(request):
    return set(core_utils.get_user_projects(request).values_list('id', flat=True))


def _downloadable_queryset(request, project_ids=None):
    """
    Layers with allow_download that the user can read, published in some project
    the user can see. External base maps have no WFS/WCS, so they are left out.
    """
    if request.user and request.user.is_authenticated:
        qs = get_layerread_by_user(request)
    else:
        qs = Layer.objects.filter(get_public_layers_query())
    if project_ids is None:
        project_ids = _visible_project_ids(request)
    return (
        qs.filter(allow_download=True, external=False, datastore__isnull=False)
        .filter(Q(type__istartswith='v_') | Q(type__istartswith='c_'))
        .filter(layer_group__projectlayergroup__project_id__in=project_ids)
        .select_related('datastore__workspace', 'layer_group')
        .distinct()
        .order_by('title', 'name', 'id')
    )


def _apply_search_and_facets(qs, params):
    q = (params.get('q') or '').strip()
    if q:
        qs = qs.filter(
            Q(title__icontains=q)
            | Q(name__icontains=q)
            | Q(abstract__icontains=q)
            | Q(datastore__workspace__name__icontains=q)
            | Q(datastore__name__icontains=q)
            | Q(datastore__description__icontains=q)
            | Q(layer_group__name__icontains=q)
            | Q(layer_group__title__icontains=q)
        )

    project_id = params.get('project_id')
    if project_id:
        qs = qs.filter(layer_group__projectlayergroup__project_id=project_id)

    layergroup_id = params.get('layergroup_id')
    if layergroup_id:
        qs = qs.filter(layer_group_id=layergroup_id)

    workspace_id = params.get('workspace_id')
    if workspace_id:
        qs = qs.filter(datastore__workspace_id=workspace_id)

    datastore_id = params.get('datastore_id')
    if datastore_id:
        qs = qs.filter(datastore_id=datastore_id)

    return qs.distinct()


def _projects_map_for_layers(layers, project_ids):
    """Projects of each layer group, limited to those the user can see."""
    group_ids = {layer.layer_group_id for layer in layers if layer.layer_group_id}
    projects_map = {gid: [] for gid in group_ids}
    if not group_ids:
        return projects_map
    plgs = ProjectLayerGroup.objects.filter(
        layer_group_id__in=group_ids, project_id__in=project_ids
    ).select_related('project')
    for plg in plgs:
        projects_map.setdefault(plg.layer_group_id, []).append({
            'id': plg.project_id,
            'name': plg.project.name,
            'title': getattr(plg.project, 'title', None) or plg.project.name,
            'description': plg.project.description or '',
        })
    return projects_map


def _build_groups(layers, group_by, projects_map, request, polygon_ids=None):
    if group_by == 'layergroup':
        # Dentro del grupo, el orden configurado en el grupo (el del visor), no el alfabético
        layers = sorted(layers, key=lambda lyr: (-(lyr.order or 0), -lyr.id))
    groups = {}
    for layer in layers:
        serialized = _serialize_layer(
            layer, request=request, projects_map=projects_map, polygon_ids=polygon_ids)
        keys = []
        if group_by == 'project':
            projects = serialized.get('projects') or []
            if not projects:
                keys.append(('none', None, 'Sem projeto', 'Sem projeto', ''))
            else:
                for project in projects:
                    keys.append(('project', project['id'], project['name'], project['title'],
                                 project.get('description', '')))
        elif group_by == 'layergroup':
            lg = serialized.get('layergroup')
            if lg:
                keys.append(('layergroup', lg['id'], lg['name'], lg['title'], ''))
            else:
                keys.append(('none', None, 'Sem grupo', 'Sem grupo', ''))
        elif group_by == 'workspace':
            ws = serialized.get('workspace')
            if ws:
                keys.append(('workspace', ws['id'], ws['name'], ws['name'], ws['description']))
            else:
                keys.append(('none', None, 'Sem workspace', 'Sem workspace', ''))
        elif group_by == 'datastore':
            ds = serialized.get('datastore')
            if ds:
                keys.append(('datastore', ds['id'], ds['name'], ds['name'], ds['description']))
            else:
                keys.append(('none', None, 'Sem datastore', 'Sem datastore', ''))
        else:
            keys.append(('all', None, 'Todas', 'Todas', ''))

        for key_type, key_id, name, title, description in keys:
            bucket_key = '%s:%s' % (key_type, key_id)
            if bucket_key not in groups:
                groups[bucket_key] = {
                    'id': key_id,
                    'type': key_type,
                    'name': name,
                    'title': title,
                    'description': description,
                    'layers': [],
                }
            groups[bucket_key]['layers'].append(serialized)

    return sorted(groups.values(), key=lambda g: (g['title'] or g['name'] or '').lower())


class DownloadLayersPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = 'page_size'
    max_page_size = 200


class DownloadLayersView(APIView):
    """
    GET /gvsigonline/services/api/v1/download/layers/
    Catalog of layers with allow_download that the user can read.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        project_ids = _visible_project_ids(request)
        qs = _apply_search_and_facets(
            _downloadable_queryset(request, project_ids), request.query_params)
        group_by = (request.query_params.get('group_by') or '').strip().lower()
        valid_groups = {'project', 'layergroup', 'workspace', 'datastore'}

        if group_by in valid_groups:
            # Cap for tree payload; sidebar can still search/filter.
            layers = list(qs[:1000])
            projects_map = _projects_map_for_layers(layers, project_ids)
            polygon_ids = cached_polygon_layer_ids()
            groups = _build_groups(layers, group_by, projects_map, request, polygon_ids)
            return Response({
                'count': qs.count(),
                'group_by': group_by,
                'groups': groups,
                'results': [
                    _serialize_layer(layer, request=request, projects_map=projects_map,
                                     polygon_ids=polygon_ids)
                    for layer in layers
                ],
            })

        paginator = DownloadLayersPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        projects_map = _projects_map_for_layers(page, project_ids)
        polygon_ids = cached_polygon_layer_ids()
        results = [
            _serialize_layer(layer, request=request, projects_map=projects_map,
                             polygon_ids=polygon_ids)
            for layer in page
        ]
        return paginator.get_paginated_response(results)


def _layer_description_fields(layer, lang):
    """Same field description the viewer receives in projectconf (type, pk, translate)."""
    try:
        from gvsigol_plugin_projectapi.infoserializer import LayerSerializer
        description = LayerSerializer(layer, context={'lang': lang}).get_description_(layer)
        if description and description.get('fields'):
            return description['fields']
    except Exception:
        pass

    from gvsigol_services import views as services_views
    from gvsigol_services import utils as services_utils
    result = services_views.describe_feature_type(layer.name, layer.datastore.workspace.name)
    fields = result.get('fields', [])
    try:
        i, table, schema = services_utils.get_db_connect_from_layer(layer)
        with i as con:
            pks = set(con.get_pk_columns(table, schema=schema) or [])
    except Exception:
        pks = set()
    for field in fields:
        field['pk'] = 'YES' if field['name'] in pks or field.get('is_pk') else 'NO'
        field.setdefault('visible', True)
        field.setdefault('translate', field['name'])
    return fields


class DownloadLayerDescriptionView(APIView):
    """
    GET /gvsigonline/services/api/v1/download/layers/<id>/description/
    Field description of a downloadable layer or an active clip layer (used by
    filter and selection).
    """
    permission_classes = [AllowAny]

    def get(self, request, layer_id):
        layer = _downloadable_queryset(request).filter(id=layer_id).first()
        if layer is None and layer_id in _readable_clip_layer_ids(request):
            layer = Layer.objects.filter(id=layer_id).first()
        if layer is None or not layer.datastore_id:
            return Response({'detail': 'Layer not found'}, status=404)
        lang = request.query_params.get('lang') or 'es'
        return Response({'fields': _layer_description_fields(layer, lang)})


def _offered_clip_entries():
    """Clip layers are only offered for public layers that allow downloads."""
    return DownloadClipLayer.objects.filter(
        active=True, layer__allow_download=True, layer__public=True
    )


def _readable_clip_layer_ids(request):
    if request.user and request.user.is_authenticated:
        readable = get_layerread_by_user(request)
    else:
        readable = Layer.objects.filter(get_public_layers_query())
    active = _offered_clip_entries().values_list('layer_id', flat=True)
    return set(readable.filter(id__in=active).values_list('id', flat=True))


@functools.lru_cache(maxsize=None)
def _download_featurelist_view():
    """
    Feature list by extent (box selection / clip by another layer) for anonymous
    users too, limited to downloadable layers and active preferred clip layers.
    The featureapi endpoint requires authentication.
    """
    from gvsigol_plugin_featureapi.api_feature import FeaturesExtentView

    class DownloadFeatureListView(FeaturesExtentView):
        permission_classes = [AllowAny]

        def get(self, request, layer_id):
            allowed = _downloadable_queryset(request).filter(id=layer_id).exists()
            if not allowed and layer_id not in _readable_clip_layer_ids(request):
                return Response({'detail': 'Layer not found'}, status=404)
            return super().get(request, layer_id)

    return DownloadFeatureListView.as_view()


def download_featurelist(request, layer_id):
    return _download_featurelist_view()(request, layer_id=layer_id)


class DownloadClipLayersView(APIView):
    """
    GET /gvsigonline/services/api/v1/download/clip-layers/
    Active preferred clip layers readable by the current user.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        if request.user and request.user.is_authenticated:
            readable_ids = set(
                get_layerread_by_user(request).values_list('id', flat=True)
            )
        else:
            readable_ids = set(
                Layer.objects.filter(get_public_layers_query()).values_list('id', flat=True)
            )

        poly_ids = polygon_layer_ids()
        allowed_ids = readable_ids.intersection(poly_ids)
        entries = (
            _offered_clip_entries().filter(layer_id__in=allowed_ids)
            .select_related('layer__datastore__workspace', 'layer__layer_group')
            .order_by('order', 'id')
        )
        lang = request.query_params.get('lang') or 'es'
        results = []
        for entry in entries:
            layer_data = _serialize_layer(entry.layer, request=request)
            results.append({
                'id': entry.id,
                'label': entry.label or entry.layer.title or entry.layer.name,
                'order': entry.order,
                'filter_fields': _clip_filter_fields(entry, lang),
                'layer': layer_data,
            })
        return Response({'count': len(results), 'results': results})


def _clip_filter_fields(entry, lang):
    names = [name for name in (entry.filter_fields or []) if name]
    if not names:
        return []
    labels = {}
    try:
        for field in _layer_description_fields(entry.layer, lang):
            labels[field['name']] = field.get('translate') or field['name']
    except Exception:
        pass
    return [{'name': name, 'label': labels.get(name, name)} for name in names]


def _readable_clip_entry(request, entry_id):
    entry = (
        _offered_clip_entries().filter(id=entry_id)
        .select_related('layer__datastore')
        .first()
    )
    if entry is None or entry.layer_id not in _readable_clip_layer_ids(request):
        return None
    return entry


CLIP_VALUES_LIMIT = 1000


class DownloadClipLayerValuesView(APIView):
    """
    GET /gvsigonline/services/api/v1/download/clip-layers/<entry_id>/values/
        ?field=<name>&filters=<json {field: [values]}>&q=<text>

    Distinct values of one quick-filter field, restricted by the values already
    chosen in the other quick-filter fields (cascading selects).
    """
    permission_classes = [AllowAny]

    def get(self, request, entry_id):
        import json
        from psycopg2 import sql as sqlbuilder
        from gvsigol_services import utils as services_utils

        entry = _readable_clip_entry(request, entry_id)
        if entry is None:
            return Response({'detail': 'Clip layer not found'}, status=404)

        allowed = [name for name in (entry.filter_fields or []) if name]
        field = request.query_params.get('field')
        if field not in allowed:
            return Response({'detail': 'Field is not a quick filter'}, status=400)
        try:
            filters = json.loads(request.query_params.get('filters') or '{}')
        except ValueError:
            return Response({'detail': 'Invalid filters'}, status=400)

        conditions = [sqlbuilder.SQL('{} IS NOT NULL').format(sqlbuilder.Identifier(field))]
        params = []
        for name, values in (filters or {}).items():
            if name == field or name not in allowed or not values:
                continue
            conditions.append(
                sqlbuilder.SQL('{}::text = ANY(%s)').format(sqlbuilder.Identifier(name))
            )
            params.append([str(value) for value in values])
        search = (request.query_params.get('q') or '').strip()
        if search:
            conditions.append(
                sqlbuilder.SQL('{}::text ILIKE %s').format(sqlbuilder.Identifier(field))
            )
            params.append('%' + search + '%')

        try:
            i, table, schema = services_utils.get_db_connect_from_layer(entry.layer)
            with i as con:
                query = sqlbuilder.SQL(
                    'SELECT DISTINCT {field} FROM {schema}.{table} WHERE {where} '
                    'ORDER BY {field} LIMIT {limit}'
                ).format(
                    field=sqlbuilder.Identifier(field),
                    schema=sqlbuilder.Identifier(schema),
                    table=sqlbuilder.Identifier(table),
                    where=sqlbuilder.SQL(' AND ').join(conditions),
                    limit=sqlbuilder.Literal(CLIP_VALUES_LIMIT + 1),
                )
                con.cursor.execute(query, params)
                values = [row[0] for row in con.cursor.fetchall()]
        except Exception as e:
            return Response({'detail': 'Values cannot be queried: %s' % e}, status=400)

        return Response({
            'field': field,
            'values': values[:CLIP_VALUES_LIMIT],
            'truncated': len(values) > CLIP_VALUES_LIMIT,
        })
