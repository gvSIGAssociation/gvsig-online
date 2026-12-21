"""API de las novedades de la versión (ver whats_new): la usan la ventana de la administración (sesión de
Django) y la del visor (token OIDC/JWT de la SPA)."""
import logging
import mimetypes

from django.http import FileResponse, Http404
from django.shortcuts import render
from django.utils.translation import pgettext
from django.views.decorators.http import require_safe
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.views import APIView

from gvsigol_core import docs_center as dc
from gvsigol_core import whats_new
from gvsigol_core.public_api.throttling import public_api_throttle

logger = logging.getLogger('gvsigol')


def _auth_classes():
    """Las de la API (token de la SPA) y la sesión de Django (ventana de la administración).
    SessionAuthentication exige el token CSRF en POST. La configuración global de DRF no cambia."""
    classes = list(api_settings.DEFAULT_AUTHENTICATION_CLASSES)
    if not any(issubclass(c, SessionAuthentication) for c in classes):
        classes.append(SessionAuthentication)
    return classes


def _lang(request) -> str:
    """?lang= de la SPA si es un idioma conocido; si no, el de la petición."""
    asked = dc._normalize_lang(request.query_params.get('lang') if hasattr(request, 'query_params')
                               else request.GET.get('lang'))
    if asked and (asked in dc.KNOWN_LANGS or asked in dc.env_lang_codes()):
        return asked
    return getattr(request, 'LANGUAGE_CODE', None) or dc.main_lang()


class WhatsNewView(APIView):
    """GET ?side=viewer|admin&lang=xx → novedades de la release instalada para el usuario.

    Sin sesión responde enabled=false (no un 401): el visor público también pregunta."""
    authentication_classes = _auth_classes()
    permission_classes = [AllowAny]

    def get(self, request):
        side = request.query_params.get('side') or None
        if side is not None and side not in whats_new.SIDES:
            return Response({'error': 'bad_side'}, status=status.HTTP_400_BAD_REQUEST)
        data = whats_new.payload(request.user, _lang(request), side)
        response = Response(data)
        response['Cache-Control'] = 'no-store'
        return response


class WhatsNewSeenView(APIView):
    """POST {"ids": [...]} → marca esas novedades como vistas. Responde las que se han marcado."""
    authentication_classes = _auth_classes()
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ids = request.data.get('ids') if isinstance(request.data, dict) else None
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(ids) > 200:
            return Response({'error': 'bad_request'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'seen': whats_new.mark_seen(request.user, ids)})


@public_api_throttle()
@require_safe
def whats_new_file(request, path):
    """Imagen de una novedad (solo las citadas en novedades.yml)."""
    located = whats_new.image_file(path, _lang(request))
    if located is None:
        raise Http404()
    content_type = mimetypes.guess_type(located)[0] or 'application/octet-stream'
    response = FileResponse(open(located, 'rb'), content_type=content_type)
    response['X-Content-Type-Options'] = 'nosniff'
    # Un SVG no puede ejecutar código aunque se abra directamente
    response['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    response['Cache-Control'] = 'public, max-age=3600'
    return response


@public_api_throttle()
@require_safe
def whats_new_history(request):
    """Página «Novedades» del centro de documentación: la versión instalada y las anteriores, con las
    novedades que ve el usuario (destacadas como tarjetas y el resto en lista) y un filtro por lado."""
    from django.contrib.auth.views import redirect_to_login
    from django.utils.dateparse import parse_date
    from gvsigol_core import views_docs

    if not whats_new.enabled():
        raise Http404()
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    lang = _lang(request)
    blocks = whats_new.history(request.user, lang)
    sides = set()
    for block in blocks:
        block['date_value'] = parse_date(block['date']) if block['date'] else None
        for item in block['items']:
            sides.add(item['side'])
            item['image_src'] = '%s?lang=%s' % (item['image_url'], lang) if item['image_url'] else None
    return render(request, 'whats_new_history.html', {
        'title': pgettext('whats_new', "What's new"),
        'releases': blocks,
        'filter_sides': len(sides) > 1,
        'nav': views_docs._navigation(request, None, None, whats_new_current=True),
    })
