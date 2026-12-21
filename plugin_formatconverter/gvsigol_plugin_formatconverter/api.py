# -*- coding: utf-8 -*-
"""
Endpoints propios de la app de conversión (todos exigen sesión). La lógica de conversión y los
endpoints comunes (formatos y conversión en una llamada) están en el núcleo:
gvsigol_core.format_conversion (core/api/v1/format_conversion/...).

  POST   formatconverter/api/v1/uploads/                     (multipart: file)
  GET    formatconverter/api/v1/uploads/<id>/
  DELETE formatconverter/api/v1/uploads/<id>/
  GET    formatconverter/api/v1/uploads/<id>/?encoding=
  GET    formatconverter/api/v1/uploads/<id>/preview/?layer=&s_srs=&geometry={json}&encoding=
  GET    formatconverter/api/v1/uploads/<id>/data/?layer=&encoding=   (primeras filas, solo atributos)
  POST   formatconverter/api/v1/uploads/<id>/convert/        (JSON; asíncrono, 202 con el trabajo)

Además de la sesión, exigen acceso a la aplicación «converter» de Aplicaciones (la registra la
migración 0001): pública, o con alguno de los roles asignados en su ficha. El superusuario,
siempre. Sin acceso, 403 con el error app_forbidden.
"""
import json

from django.http import HttpResponse
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from gvsigol_core.format_conversion import service
from gvsigol_core.format_conversion.api import (
    AuthenticatedConverterView, start_conversion)
from gvsigol_core.utils import get_user_applications

APP_NAME = 'converter'


def can_use_converter(request):
    """La misma regla que la lista de aplicaciones del usuario (get_user_applications)."""
    return get_user_applications(request).filter(name=APP_NAME).exists()


class ConverterAppView(AuthenticatedConverterView):
    """Endpoints de la app de conversión: sesión y acceso a la aplicación."""

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not can_use_converter(request):
            raise service.ConversionError('app_forbidden', status=403)


def _upload_payload(upload_id, encoding=None):
    _, name = service.source_path(upload_id)
    info = service.inspect_upload(upload_id, encoding)
    return {'upload_id': upload_id, 'name': name, 'driver': info['driver'], 'layers': info['layers'],
            'encoding_selectable': info['encoding_selectable'],
            'encoding': service.validate_encoding(encoding)}


class UploadView(ConverterAppView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        upload = request.FILES.get('file')
        if not upload:
            raise service.ConversionError('file_required')
        upload_id = service.store_upload(upload)
        try:
            return Response(_upload_payload(upload_id), status=201)
        except service.ConversionError:
            service.discard_upload(upload_id)
            raise


class UploadDetailView(ConverterAppView):
    def get(self, request, upload_id):
        return Response(_upload_payload(upload_id, request.query_params.get('encoding')))

    def delete(self, request, upload_id):
        service.discard_upload(upload_id)
        return Response(status=204)


class UploadPreviewView(ConverterAppView):
    def get(self, request, upload_id):
        geometry = request.query_params.get('geometry')
        if geometry:
            try:
                geometry = json.loads(geometry)
            except ValueError:
                raise service.ConversionError('invalid_geometry_columns')
        data = service.preview(upload_id, request.query_params.get('layer'),
                               request.query_params.get('s_srs'), geometry,
                               request.query_params.get('encoding'))
        if data is None:
            return Response({'type': 'FeatureCollection', 'features': []})
        return HttpResponse(data, content_type='application/geo+json')


class UploadDataView(ConverterAppView):
    def get(self, request, upload_id):
        return Response(service.data_rows(upload_id, request.query_params.get('layer'),
                                          request.query_params.get('encoding')))


class UploadConvertView(ConverterAppView):
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def post(self, request, upload_id):
        # Asíncrono: 202 con el trabajo; estado y descarga en core/.../jobs/<id>/
        return start_conversion(request, upload_id)
