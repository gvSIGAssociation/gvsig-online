# -*- coding: utf-8 -*-
"""
API de conversión de formatos del núcleo.

  GET  core/api/v1/format_conversion/formats/                  (pública: solo lista formatos)
  POST core/api/v1/format_conversion/convert/                  (con sesión; multipart: file, format,
                                                                layers, t_srs, s_srs, options)
  POST core/api/v1/format_conversion/results/<id>/convert/     (sin sesión, solo resultados del
                                                                cálculo temporal)
  GET  core/api/v1/format_conversion/jobs/<job_id>/            (estado del trabajo)
  GET  core/api/v1/format_conversion/jobs/<job_id>/download/   (fichero convertido)

Las conversiones son asíncronas (Celery): los POST devuelven 202 con el id del
trabajo, y el cliente consulta su estado hasta poder descargar el fichero.

Convertir sin sesión solo se permite con los resultados que genera el propio
servidor en el cálculo temporal de atributos. Cualquier fichero que suba un
usuario exige estar autenticado.

El plugin gvsigol_plugin_formatconverter reutiliza estas clases y helpers para
los endpoints propios de la app (subida, inspección, vista previa).
"""
import json
import os
import shutil

from django.http import FileResponse
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.views import APIView

from . import formats as fmt
from . import service
from gvsigol_core.public_api.throttling import ClientAnonRateThrottle, client_key


class ConverterThrottle(ClientAnonRateThrottle):
    scope = 'formatconverter'

    def get_rate(self):
        return service.setting('FORMATCONVERTER_RATE')


class ConverterView(APIView):
    # Pública: solo para lo que no convierte ficheros del usuario
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ConverterThrottle]

    def handle_exception(self, exc):
        if isinstance(exc, service.ConversionError):
            return Response({'error': exc.code, 'detail': exc.detail}, status=exc.status)
        return super().handle_exception(exc)


class AuthenticatedConverterView(ConverterView):
    """Convertir o inspeccionar ficheros subidos por el usuario: exige sesión."""
    authentication_classes = api_settings.DEFAULT_AUTHENTICATION_CLASSES
    permission_classes = [IsAuthenticated]


def conversion_params(data):
    layers = data.get('layers')
    if isinstance(layers, str):
        try:
            layers = json.loads(layers)
        except ValueError:
            layers = [l for l in layers.split(',') if l]
    options = data.get('options') or {}
    if isinstance(options, str):
        try:
            options = json.loads(options)
        except ValueError:
            options = {}
    return {
        'output_format': data.get('format'),
        'layer_names': layers or None,
        't_srs': data.get('t_srs') or None,
        's_srs': data.get('s_srs') or None,
        'options': options if isinstance(options, dict) else {},
    }


class CleanupFileResponse(FileResponse):
    """Borra las carpetas indicadas al terminar de enviar el fichero."""

    def __init__(self, *args, cleanup=(), **kwargs):
        super().__init__(*args, **kwargs)
        self._cleanup_dirs = cleanup

    def close(self):
        super().close()
        for path in self._cleanup_dirs:
            shutil.rmtree(path, ignore_errors=True)


def file_response(path, filename, mime, cleanup):
    response = CleanupFileResponse(open(path, 'rb'), as_attachment=True, filename=filename,
                                   content_type=mime, cleanup=cleanup)
    # Desde otro origen (servidor de desarrollo) el navegador oculta la cabecera
    # si no se expone, y la descarga perdería el nombre del fichero
    response['Access-Control-Expose-Headers'] = 'Content-Disposition'
    return response


class FormatsView(ConverterView):
    def get(self, request):
        return Response(fmt.public_formats(service.setting('FORMATCONVERTER_MAX_UPLOAD_MB')))


def job_accepted(job_id):
    """Respuesta de un trabajo encolado: el cliente consulta jobs/<id>/."""
    return Response({
        'job_id': job_id,
        'status': service.JOB_QUEUED,
        'status_url': 'jobs/%s/' % job_id,
    }, status=202)


def start_conversion(request, upload_id, public=False):
    """Encola la conversión de una subida y devuelve la respuesta 202."""
    user = getattr(request, 'user', None)
    owner_id = user.id if user is not None and user.is_authenticated else None
    job_id = service.create_job(upload_id, conversion_params(request.data),
                                public=public, owner_id=owner_id)
    service.enqueue_job(job_id)
    return job_accepted(job_id)


class ConvertView(AuthenticatedConverterView):
    """Subir y convertir (lo usa el visor con las capas temporales). Asíncrono."""
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        upload = request.FILES.get('file')
        if not upload:
            raise service.ConversionError('file_required')
        upload_id = service.store_upload(upload)
        try:
            return start_conversion(request, upload_id)
        except Exception:
            service.discard_upload(upload_id)
            raise


class ResultConvertView(ConverterView):
    """
    Convierte un resultado del cálculo temporal de atributos (GeoJSON generado
    por el servidor). Es el único caso de conversión sin sesión: no se acepta
    ningún fichero del usuario. El resultado se conserva hasta que caduca, para
    poder descargarlo en varios formatos.
    """
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, upload_id):
        if service.upload_origin(upload_id) != service.ORIGIN_CALCULATED_TEMPORARY:
            raise service.ConversionError('invalid_upload_id', status=404)
        # Cuota de espacio: la del cliente que pide y la del que generó el
        # resultado (la conversión se guarda junto a él)
        service.ensure_client_quota(client_key(request))
        service.ensure_client_quota(service.upload_client(upload_id))
        return start_conversion(request, upload_id, public=True)


class JobPollThrottle(ClientAnonRateThrottle):
    """Consultar el estado de un trabajo es barato: límite propio, más alto."""
    scope = 'formatconverter_jobs'

    def get_rate(self):
        return service.setting('FORMATCONVERTER_JOB_POLL_RATE')


class JobAccessMixin(object):
    """
    Un trabajo público (resultado del cálculo temporal) se consulta sin sesión;
    el resto, solo su propietario (o un superusuario). Se usa la autenticación
    por defecto para reconocer al usuario, pero sin exigirla.
    """
    authentication_classes = api_settings.DEFAULT_AUTHENTICATION_CLASSES
    permission_classes = [AllowAny]
    throttle_classes = [JobPollThrottle]

    def get_job(self, request, job_id):
        job = service.read_job(job_id)
        if job.get('public'):
            return job
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            raise service.ConversionError('login_required', status=401)
        if not user.is_superuser and job.get('owner_id') != user.id:
            raise service.ConversionError('job_not_found', status=404)
        return job


class JobView(JobAccessMixin, ConverterView):
    def get(self, request, job_id):
        job = self.get_job(request, job_id)
        payload = {'job_id': job_id, 'status': job['status']}
        if job['status'] == service.JOB_DONE:
            payload.update(filename=job.get('filename'),
                           download_url='jobs/%s/download/' % job_id)
        elif job['status'] == service.JOB_ERROR:
            payload.update(error=job.get('error'), detail=job.get('detail') or '')
        return Response(payload)


class JobDownloadView(JobAccessMixin, ConverterView):
    def get(self, request, job_id):
        self.get_job(request, job_id)
        path, filename, mime = service.job_result(job_id)
        # El fichero se conserva hasta que caduca la subida: se puede volver a descargar
        return file_response(path, filename, mime, cleanup=[])
