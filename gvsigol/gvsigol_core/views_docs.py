"""Vistas del lector de documentación en Markdown (ver docs_center)."""
from collections import OrderedDict
from functools import wraps
import html
import logging
import mimetypes
import os
from urllib.parse import quote

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import pgettext
from django.views.decorators.http import require_safe

from django.conf import settings

from gvsigol_core import docs_center as dc
from gvsigol_core import docs_pdf
from gvsigol_core.public_api.throttling import public_api_throttle

logger = logging.getLogger('gvsigol')

# Ficheros que se pueden servir desde docs/: imágenes y recursos descargables
_INLINE_TYPES = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg'}
_DOWNLOAD_TYPES = {'.sld', '.xml', '.json', '.geojson', '.csv', '.txt', '.pdf', '.zip', '.qml', '.qgs'}


def _requires_reader(view):
    """Sin Markdown o nh3 no hay lector: las direcciones de los manuales llevan a la página de
    documentación, que muestra los PDF."""
    @wraps(view)
    def wrap(request, *args, **kwargs):
        if not dc.available():
            return redirect('documentation')
        return view(request, *args, **kwargs)
    return wrap


def _deny(request):
    """Sin sesión se pide iniciarla; con sesión, el manual no existe para este usuario."""
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    raise Http404()


def _lang(request):
    return getattr(request, 'LANGUAGE_CODE', None) or dc.main_lang()


def _navigation(request, current_manual, current_page, faq_current=False, whats_new_current=False):
    """Índice lateral: las novedades de la versión y las preguntas frecuentes (si el usuario las ve)
    y los manuales visibles con sus páginas."""
    lang = _lang(request)
    nav = []
    from gvsigol_core import whats_new
    if request.user.is_authenticated and whats_new.enabled() and whats_new.installed_release():
        nav.append({'title': pgettext('whats_new', "What's new"), 'icon': 'fa-star',
                    'current': whats_new_current, 'url': reverse('whats_new_history'), 'pages': []})
    if dc.visible_faq(request.user):
        nav.append({'title': pgettext('documentation', 'Frequently asked questions'), 'icon': 'fa-question-circle',
                    'current': faq_current, 'url': reverse('documentation_faq'), 'pages': []})
    manuals = dc.visible_manuals(request.user)
    for manual in manuals:
        if manual.external:     # se lee en la web pública: solo el enlace (T35)
            nav.append({'title': dc.text_for(manual.title, lang), 'icon': manual.icon, 'current': False,
                        'url': dc.public_url(manual, lang=lang), 'external': True, 'pages': []})
            continue
        pages = [{
            'title': dc.page_title(manual, page, lang),
            'url': dc.page_url(manual, page),
            'current': manual is current_manual and page is current_page,
        } for page in dc.visible_pages(request.user, manual)]
        nav.append({
            'title': dc.text_for(manual.title, lang),
            'icon': manual.icon,
            'current': manual is current_manual,
            'url': pages[0]['url'] if pages else '#',
            'pages': pages,
        })
    return nav


@public_api_throttle()
@_requires_reader
@require_safe
def documentation_manual(request, app, manual):
    """La dirección de un manual lleva a su primera página visible."""
    found = dc.find_manual(app, manual)
    if not found or not dc.can_see_manual(request.user, found):
        return _deny(request)
    if found.external:
        return redirect(dc.public_url(found, lang=_lang(request)))
    pages = dc.visible_pages(request.user, found)
    if not pages:
        return _deny(request)
    return redirect(dc.page_url(found, pages[0]))


def feedback_email() -> str:
    """DOCS_FEEDBACK_EMAIL si está definida y es una dirección válida; si no, cadena vacía."""
    email = str(getattr(settings, 'DOCS_FEEDBACK_EMAIL', '') or '').strip()
    if not email:
        return ''
    try:
        validate_email(email)
    except ValidationError:
        logger.warning('DOCS_FEEDBACK_EMAIL no es una dirección de correo válida: no se muestra el botón de comentarios')
        return ''
    return email


def _feedback(request, subject: str):
    """Enlace para enviar un comentario sobre la página (T33), o None sin DOCS_FEEDBACK_EMAIL.

    Solo un mailto: el correo lo envía el usuario desde su programa; gvSIG Online no envía ni guarda
    nada."""
    email = feedback_email()
    if not email:
        return None
    body = pgettext('documentation', 'Page: {url}').format(url=request.build_absolute_uri()) + '\n\n'
    return {
        'email': email,
        'mailto': 'mailto:%s?subject=%s&body=%s' % (quote(email, safe='@'), quote(subject), quote(body)),
    }


@public_api_throttle()
@_requires_reader
@require_safe
def documentation_page(request, app, manual, page):
    found = dc.find_manual(app, manual)
    current = found.page(page) if found else None
    if not found or not current or not dc.can_see_manual(request.user, found) \
            or not dc.can_see(request.user, current.audience):
        return _deny(request)

    lang = _lang(request)
    if found.external:
        return redirect(dc.public_url(found, current, lang))
    rendered = dc.render(found, current, lang)
    if rendered is None:
        raise Http404()

    pages = dc.visible_pages(request.user, found)
    index = pages.index(current)
    neighbour = lambda p: {'title': dc.page_title(found, p, lang), 'url': dc.page_url(found, p)} if p else None

    manual_title = dc.text_for(found.title, lang)
    return render(request, 'documentation_page.html', {
        'manual_title': manual_title,
        'feedback': _feedback(request, pgettext('documentation', 'Comment on the manual «{manual}»: {page}').format(
            manual=manual_title, page=html.unescape(rendered.title))),
        'manual_url': dc.page_url(found, pages[0]),
        'pdf_url': reverse('documentation_pdf', kwargs={'app': found.app, 'manual': found.slug})
                   if docs_pdf.available() else None,
        'page': rendered,
        'fallback_lang': rendered.lang if dc.is_fallback(rendered.lang, lang) else None,
        'nav': _navigation(request, found, current),
        'previous': neighbour(pages[index - 1] if index > 0 else None),
        'next': neighbour(pages[index + 1] if index + 1 < len(pages) else None),
    })


@public_api_throttle()
@_requires_reader
@require_safe
def documentation_faq(request):
    """Preguntas frecuentes (T26–T28) que ve el usuario, con un filtro por texto y por tema en el
    navegador. Cada una tiene su dirección: #faq-<id>."""
    items = dc.visible_faq(request.user)
    if not items:
        return _deny(request)
    lang = _lang(request)
    found = dc.faq()
    entries, topics = [], OrderedDict()
    for item in items:
        answer, used = dc.faq_answer_html(item, lang)
        for topic in item.topics:
            topics.setdefault(topic, found.topic_label(topic, lang))
        entries.append({
            'id': item.id,
            'question': dc.text_for(item.question, lang),
            'answer': answer,
            'lang': used,
            'topics': [{'id': t, 'label': topics[t]} for t in item.topics],
        })
    title = pgettext('documentation', 'Frequently asked questions')
    return render(request, 'documentation_faq.html', {
        'title': title,
        'entries': entries,
        'topics': [{'id': t, 'label': label} for t, label in topics.items()],
        'nav': _navigation(request, None, None, faq_current=True),
        'feedback': _feedback(request, pgettext('documentation', 'Comment on the frequently asked questions')),
    })


@public_api_throttle('public_heavy', 'PUBLIC_API_HEAVY_RATE')
@_requires_reader
@require_safe
def documentation_pdf(request, app, manual):
    """El manual entero en PDF, con las páginas que ve el usuario y en su idioma."""
    found = dc.find_manual(app, manual)
    if not found or not dc.can_see_manual(request.user, found):
        return _deny(request)
    if found.external:
        raise Http404()     # su PDF, si lo hay, es el de la web pública
    pages = dc.visible_pages(request.user, found)
    if not pages:
        return _deny(request)
    if not docs_pdf.available():
        raise Http404()
    # Los textos del PDF (índice, página, fecha) vienen con la plantilla, en pdf.yml
    site_name = getattr(settings, 'GVSIGOL_NAME', '') or 'gvSIG Online'
    try:
        result = docs_pdf.manual_pdf(found, pages, _lang(request), request.build_absolute_uri('/'), site_name)
    except Exception:
        logger.exception('Error al generar el PDF del manual %s/%s', app, manual)
        return HttpResponse(pgettext('documentation', 'The PDF could not be generated. Use Print instead.'),
                            status=500, content_type='text/plain; charset=utf-8')
    if result is None:
        raise Http404()
    path, filename = result
    response = FileResponse(open(path, 'rb'), content_type='application/pdf', as_attachment=True, filename=filename)
    response['X-Content-Type-Options'] = 'nosniff'
    # Sin copia en el navegador: cada descarga pide la versión actual del manual
    response['Cache-Control'] = 'no-store'
    return response


@public_api_throttle()
@require_safe
def documentation_file(request, app, path):
    """Imágenes y recursos de la carpeta docs/ de una app."""
    manuals = [m for m in dc.all_manuals() if m.app == app]
    if not manuals:
        raise Http404()
    if not any(dc.can_see_manual(request.user, m) for m in manuals):
        return _deny(request)

    rel = dc.safe_relpath(path)
    ext = os.path.splitext(rel or '')[1].lower()
    if not rel or ext not in _INLINE_TYPES | _DOWNLOAD_TYPES:
        raise Http404()

    located = dc.locate_file(app, rel)
    if located is None:
        raise Http404()
    return _file_response(open(located, 'rb'), located, ext in _DOWNLOAD_TYPES)


@public_api_throttle()
@require_safe
def documentation_card_file(request, app, card):
    """PDF de una tarjeta de la página de documentación (cards y overrides del docs.yml de una app),
    en el idioma del usuario o en el de respaldo. Se abre en el navegador."""
    found = dc.find_card(app, card)
    if not found:
        raise Http404()
    if not dc.can_see_card(request.user, found):
        return _deny(request)
    path, _used = found.file_for(_lang(request))
    if not path:
        raise Http404()
    return _file_response(open(path, 'rb'), path, False)


def _file_response(handle, name, as_attachment):
    content_type = mimetypes.guess_type(name)[0] or 'application/octet-stream'
    response = FileResponse(handle, content_type=content_type, as_attachment=as_attachment,
                            filename=os.path.basename(name))
    response['X-Content-Type-Options'] = 'nosniff'
    # Un SVG no puede ejecutar código aunque se abra directamente
    response['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    response['Cache-Control'] = 'private, max-age=300'
    return response


@public_api_throttle()
@require_safe
def documentation_feedback_info(request):
    """Dirección para comentarios (DOCS_FEEDBACK_EMAIL) y nombre de la plataforma, para la SPA.

    Pública (sin sesión), como el resto de la configuración que necesita el visor: la tarjeta de
    usuario ofrece «Enviar un comentario» también a quien no ha iniciado sesión. Sin la variable,
    email es null y la SPA no muestra la opción."""
    response = JsonResponse({
        'email': feedback_email() or None,
        'name': getattr(settings, 'GVSIGOL_NAME', '') or 'gvSIG Online',
    })
    response['Cache-Control'] = 'no-cache'
    return response
