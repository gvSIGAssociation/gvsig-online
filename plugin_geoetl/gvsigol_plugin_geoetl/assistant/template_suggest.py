# -*- coding: utf-8 -*-
"""Plantillas sugeridas por el asistente (ETL_ASSISTANT_TEMPLATES, apagado por defecto).

El asistente no crea nada: la herramienta suggest_template solo deja en la
respuesta una tarjeta con un botón que abre el listado de procesos con el modal
de la plantilla relleno (static/js/etl_templates.js). La fuente se prueba allí
y el proceso se crea solo si el usuario pulsa «Crear».
"""

import logging
import re
from urllib.parse import urlencode

LOGGER = logging.getLogger('gvsigol')

REALTIME = 'realtime'
TEMPLATES = (REALTIME,)
MAX_NAME = 100
MAX_URL = 2000
MAX_FIELD = 63

_FIELD_RE = re.compile(r'^[^\s"\'<>;]{1,63}$')


def templates_enabled():
    try:
        from gvsigol_plugin_geoetl import settings as geoetl_settings
        return bool(getattr(geoetl_settings, 'ETL_ASSISTANT_TEMPLATES', False))
    except Exception:
        return False


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def list_url():
    from django.urls import reverse
    return reverse('etl_workspace_list')


def suggest(template, name, url, id_field=''):
    """(tarjeta, errores). La tarjeta va a la respuesta; los errores, al modelo."""
    template = _text(template).lower()
    name = _text(name)[:MAX_NAME]
    url = _text(url)
    id_field = _text(id_field)
    errors = []
    if template not in TEMPLATES:
        errors.append('Plantilla desconocida: usa %s.' % ', '.join(TEMPLATES))
    if not name:
        errors.append('Falta name: un nombre corto para el proceso.')
    if not url:
        errors.append('Falta url: pregúntale al usuario la dirección del servicio JSON.')
    elif len(url) > MAX_URL:
        errors.append('La url es demasiado larga.')
    else:
        from gvsigol_plugin_geoetl.etl_security import UnsafeUrl, check_public_url
        try:
            check_public_url(url)
        except UnsafeUrl as exc:
            errors.append('%s Díselo al usuario y pídele otra dirección.' % exc)
    if id_field and not _FIELD_RE.match(id_field):
        id_field = ''           # el modal propone uno al probar la fuente
    if errors:
        return None, errors
    query = {'template': template, 'name': name, 'url': url}
    if id_field:
        query['id_field'] = id_field
    return {
        'template': template,
        'name': name,
        'url': url,
        'id_field': id_field,
        'href': list_url() + '?' + urlencode(query),
    }, []


def template_note(item):
    """Para el historial del modelo: qué plantilla sugirió en esa respuesta."""
    card = item.get('template_suggestion') if isinstance(item, dict) else None
    if not isinstance(card, dict):
        return ''
    template = card.get('template') if isinstance(card.get('template'), str) else ''
    url = card.get('url') if isinstance(card.get('url'), str) else ''
    if not template:
        return ''
    return '[Sugeriste la plantilla %s con %s; el usuario la abre y la crea desde el listado.]' % (
        template[:20], url[:300])
