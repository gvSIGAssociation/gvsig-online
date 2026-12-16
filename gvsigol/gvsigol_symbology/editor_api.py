# -*- coding: utf-8 -*-
'''
API JSON del editor de simbología del visor (/gvsigonline/symbology/api/v1/...).

Es aditiva: las vistas de la administración no cambian. Usa la autenticación DRF de la SPA
(Bearer de Keycloak, JWT o Basic según settings.REST_FRAMEWORK) y los mismos permisos que
gvsigol_symbology (editor_service.can_edit_style). La lógica está en editor_service.py.

Respuestas: {"ok": true, ...} o {"ok": false, "error": "..."} con el estado HTTP adecuado.
'''
import json
import logging

from django.utils.translation import gettext as _
from django.http import HttpResponse
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import editor_service as svc

logger = logging.getLogger("gvsigol")

_MESSAGES = {403: 'Not allowed', 404: 'Not found'}


def _error(message, status):
    return Response({'ok': False, 'error': str(message)}, status=status)


class EditorAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def handle_exception(self, exc):
        if isinstance(exc, svc.EditorConflict):
            return Response({'ok': False, 'error': str(exc), 'current': exc.current}, status=409)
        if isinstance(exc, svc.EditorError):
            message = _(_MESSAGES[exc.status]) if exc.status in _MESSAGES else str(exc)
            return _error(message, exc.status)
        return super().handle_exception(exc)


def _payload(request):
    '''JSON, o multipart con el JSON en «payload» (tabla de color con imagen de leyenda en «file»).'''
    data = request.data
    if hasattr(data, 'getlist') and 'payload' in data:
        try:
            data = json.loads(data.get('payload'))
        except (TypeError, ValueError):
            raise svc.EditorError(_('Invalid data'), 400)
    if not isinstance(data, dict):
        raise svc.EditorError(_('Invalid data'), 400)
    return data


class LayerStylesView(EditorAPIView):
    '''GET: estilos de la capa y tipos que admite. POST: crea un estilo.'''

    def get(self, request, layer_id):
        layer = svc.get_editable_layer(request, layer_id)
        return Response({'ok': True, 'layer': svc.layer_summary(layer), 'styles': svc.list_styles(layer),
                         'allowed_types': svc.allowed_types(layer), 'ai_style': svc.ai_style(request, layer)})

    def post(self, request, layer_id):
        layer = svc.get_editable_layer(request, layer_id)
        style = svc.create_style(request, layer, _payload(request))
        return Response({'ok': True, 'style': style}, status=201)


class StyleDetailView(EditorAPIView):
    '''GET: reglas y simbolizadores. PUT: guarda cambios. DELETE: borra (con ?fingerprint=).'''

    def get(self, request, layer_id, style_id):
        layer = svc.get_editable_layer(request, layer_id)
        style = svc.get_layer_style(layer, style_id)
        return Response({'ok': True, 'style': svc.style_detail(style)})

    def put(self, request, layer_id, style_id):
        layer = svc.get_editable_layer(request, layer_id)
        style = svc.get_layer_style(layer, style_id)
        return Response({'ok': True, 'style': svc.update_style(request, layer, style, _payload(request))})

    def delete(self, request, layer_id, style_id):
        layer = svc.get_editable_layer(request, layer_id)
        style = svc.get_layer_style(layer, style_id)
        svc.delete_style(layer, style, {'fingerprint': request.query_params.get('fingerprint')})
        return Response({'ok': True})


class StyleDefaultView(EditorAPIView):
    '''POST: marca el estilo como predeterminado de la capa.'''

    def post(self, request, layer_id, style_id):
        layer = svc.get_editable_layer(request, layer_id)
        style = svc.get_layer_style(layer, style_id)
        return Response({'ok': True, 'style': svc.set_default(layer, style)})


class PreviewView(EditorAPIView):
    '''POST: crea o actualiza el estilo temporal de vista previa. DELETE ?name=: lo borra.'''

    def post(self, request, layer_id):
        layer = svc.get_editable_layer(request, layer_id)
        return Response({'ok': True, 'preview': svc.save_preview(request, layer, _payload(request))})

    def delete(self, request, layer_id):
        layer = svc.get_editable_layer(request, layer_id)
        return Response({'ok': True, 'deleted': svc.delete_preview(layer, request.query_params.get('name'), request=request)})


class EditorConfView(EditorAPIView):
    '''GET ?type=XX: campos, tipo de geometría, fuentes y bibliotecas para editar ese tipo.'''

    def get(self, request, layer_id):
        layer = svc.get_editable_layer(request, layer_id)
        style_type = (request.query_params.get('type') or '').upper()
        return Response({'ok': True, 'conf': svc.editor_conf(request, layer, style_type)})


class UniqueValuesView(EditorAPIView):
    '''GET ?field=: valores distintos del campo (valores únicos).'''

    def get(self, request, layer_id):
        layer = svc.get_editable_layer(request, layer_id)
        result = svc.unique_values(layer, request.query_params.get('field'))
        return Response({'ok': True, 'values': result['values'], 'truncated': result['truncated'],
                         'limit': result['limit']})


class MinMaxView(EditorAPIView):
    '''GET ?field=: mínimo y máximo del campo (intervalos).'''

    def get(self, request, layer_id):
        layer = svc.get_editable_layer(request, layer_id)
        return Response({'ok': True, 'range': svc.minmax_values(layer, request.query_params.get('field'))})


class AggregationZonesView(EditorAPIView):
    '''GET: capas de polígonos que pueden servir de zonas de una agrupación por áreas (AG).'''

    def get(self, request, layer_id):
        layer = svc.get_editable_layer(request, layer_id)
        return Response({'ok': True, 'zones': svc.aggregation_zones(request, layer)})


class _LibraryView(EditorAPIView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not svc.can_use_libraries(request):
            raise svc.EditorError('Not allowed', 403)


class LibrariesView(_LibraryView):
    def get(self, request):
        return Response({'ok': True, 'libraries': svc.list_libraries()})


class LibrarySymbolsView(_LibraryView):
    def get(self, request, library_id):
        return Response({'ok': True, 'rules': svc.library_symbols(library_id)})


class RampLibrariesView(_LibraryView):
    def get(self, request):
        return Response({'ok': True, 'ramp_libraries': svc.list_ramp_libraries()})


class RampLibraryView(_LibraryView):
    def get(self, request, library_id):
        return Response({'ok': True, 'folders': svc.ramp_library_tree(library_id)})


class PresetsView(EditorAPIView):
    '''
    GET: catálogo de símbolos predefinidos (symbol_presets.py), el mismo del editor de la administración.
    ?feature_type=PointSymbolizer|LineSymbolizer|PolygonSymbolizer limita a un tipo; ?lang= traduce
    los nombres al idioma del visor (si es uno de settings.LANGUAGES; si no, el de la petición).
    '''

    def get(self, request):
        from django.conf import settings
        from django.utils import translation
        from . import symbol_presets
        feature_type = request.query_params.get('feature_type') or None
        if feature_type is not None and feature_type not in symbol_presets.FEATURE_TYPES:
            return _error(_('Invalid data'), 400)
        lang = str(request.query_params.get('lang') or '').lower()
        codes = [code.lower() for code, _name in settings.LANGUAGES]
        if lang not in codes and lang.split('-')[0] in codes:
            lang = lang.split('-')[0]
        if lang in codes:
            with translation.override(lang):
                data = symbol_presets.catalog(feature_type)
        else:
            data = symbol_presets.catalog(feature_type)
        return Response({'ok': True, 'catalog': data})


class RasterStatsView(EditorAPIView):
    '''GET: estadísticas por banda del ráster (tabla de color).'''

    def get(self, request, layer_id):
        layer = svc.get_editable_layer(request, layer_id)
        return Response({'ok': True, 'bands': svc.raster_stats(layer)})


class SldImportView(EditorAPIView):
    '''POST multipart (file, name, title, is_default, type): importa un SLD como estilo nuevo.'''

    def post(self, request, layer_id):
        layer = svc.get_editable_layer(request, layer_id)
        data = request.data
        style = svc.import_sld(layer, request.FILES.get('file'), name=data.get('name') or None,
                               title=data.get('title'), is_default=str(data.get('is_default')).lower() == 'true',
                               style_type=(data.get('type') or None))
        return Response({'ok': True, 'style': style}, status=201)


class CopySourcesView(EditorAPIView):
    '''GET ?q=: capas legibles con estilos que se pueden copiar a esta capa (style_copy.py).'''

    def get(self, request, layer_id):
        from . import style_copy
        layer = svc.get_editable_layer(request, layer_id)
        query = (request.query_params.get('q') or '')[:100]
        return Response({'ok': True, 'layers': style_copy.source_layers(request, layer, query=query)})


class CopyCheckView(EditorAPIView):
    '''GET ?source_layer=&source_style=: avisos antes de copiar (campos que faltan, geometría, tipo).'''

    def get(self, request, layer_id):
        from . import style_copy
        layer = svc.get_editable_layer(request, layer_id)
        source_layer, style = style_copy.get_source(request, request.query_params.get('source_layer'),
                                                    request.query_params.get('source_style'))
        return Response({'ok': True, 'check': style_copy.check_copy(source_layer, style, layer)})


class CopyStyleView(EditorAPIView):
    '''POST {source_layer, source_style, title, is_default}: copia el estilo en esta capa.'''

    def post(self, request, layer_id):
        from . import style_copy
        layer = svc.get_editable_layer(request, layer_id)
        data = _payload(request)
        source_layer, style = style_copy.get_source(request, data.get('source_layer'), data.get('source_style'))
        new = style_copy.copy_style(source_layer, style, layer, svc.geoserver_for(layer),
                                    is_default=data.get('is_default') is True,
                                    title=str(data.get('title') or ''))
        return Response({'ok': True, 'style': svc.style_detail(new)}, status=201)


class StyleSldView(EditorAPIView):
    '''GET: el SLD publicado del estilo (para descargarlo).'''

    def get(self, request, layer_id, style_id):
        layer = svc.get_editable_layer(request, layer_id)
        style = svc.get_layer_style(layer, style_id)
        response = HttpResponse(svc.style_sld(layer, style), content_type='application/xml; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="{}.sld"'.format(style.name)
        return response
