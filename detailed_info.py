# -*- coding: utf-8 -*-
'''
Información detallada de las capas (Layer.detailed_info_*).

Dos formas de escribirla:
- «Ficha guiada» (Layer.detailed_info, JSON en texto): descripción, origen de los datos y
  descripción de los campos. El HTML de Layer.detailed_info_html se genera a partir de ella,
  así que quien lee ese HTML (visor clásico, GeoCopilot, paquetes de proyecto) no cambia.
- «HTML avanzado»: el HTML de siempre, escrito a mano.

Reglas de compatibilidad (no rompen lo que ya hay):
- Un HTML sin nada peligroso se guarda tal cual, sin re-serializar. Solo se limpia el que trae
  scripts, manejadores on*, URLs javascript:… (sanitize_html).
- Sin ficha guiada (proyectos y formularios anteriores) todo funciona como antes: manda el HTML.
- has_content() solo distingue «hay algo que enseñar» del HTML vacío o de ejemplo; no cambia nada
  guardado.

Compatible con Python 3.6 y Django 2.2 (LIBRA en PRO): TextField, sin JSONField.
'''
import html as html_lib
import json
import logging
import re

logger = logging.getLogger(__name__)

GUIDED = 'guided'
HTML = 'html'
MODES = (GUIDED, HTML)

MAX_DESCRIPTION = 5000
MAX_TEXT = 300
MAX_FIELD_DESCRIPTION = 500
MAX_FIELDS = 300

# Frecuencias de actualización: códigos ISO 19115 (MD_MaintenanceFrequencyCode), como GeoNetwork
FREQUENCIES = ('continual', 'daily', 'weekly', 'monthly', 'quarterly', 'biannually', 'annually',
               'asNeeded', 'irregular', 'notPlanned')

_FIELD_NAME = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,62}$')
_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_EMAIL = re.compile(r'^[^@\s<>"]+@[^@\s<>"]+\.[^@\s<>"]+$')
_URL = re.compile(r'^https?://[^\s<>"]+$', re.IGNORECASE)
_AUTOLINK = re.compile(r'(https?://[^\s<>"]+)', re.IGNORECASE)
_SPACES = re.compile(r'\s+')
_TAGS = re.compile(r'<[^>]*>')

# Indicios de HTML peligroso: solo entonces se limpia (el resto se guarda tal cual)
_DANGEROUS = re.compile(
    r'<\s*(script|object|embed|base|meta)\b|\son[a-z]+\s*=|(javascript|vbscript)\s*:'
    r'|data\s*:\s*text/html|\ssrcdoc\s*=',
    re.IGNORECASE)
# Contenido que se ve aunque no tenga texto
_MEDIA = re.compile(r'<\s*(img|iframe|video|audio|table|svg)\b', re.IGNORECASE)

# HTML de ejemplo que el formulario ponía por defecto, en los idiomas de gvSIG
_SAMPLE_TITLES = ('Layer title', 'Título de la capa', 'Títol de la capa', 'Título da camada')
_SAMPLE_DESCRIPTIONS = ('Layer description', 'Descripción de la capa', 'Descripció de la capa',
                        'Descrição da camada')


# ── Limpieza del HTML ────────────────────────────────────────────────────────

_ALLOWED_TAGS = {
    'a', 'abbr', 'acronym', 'address', 'article', 'aside', 'audio', 'b', 'bdi', 'bdo', 'blockquote',
    'br', 'caption', 'center', 'cite', 'code', 'col', 'colgroup', 'dd', 'del', 'details', 'dfn',
    'div', 'dl', 'dt', 'em', 'figcaption', 'figure', 'font', 'footer', 'h1', 'h2', 'h3', 'h4', 'h5',
    'h6', 'header', 'hr', 'i', 'iframe', 'img', 'ins', 'kbd', 'li', 'mark', 'ol', 'p', 'pre', 'q',
    's', 'section', 'small', 'source', 'span', 'strike', 'strong', 'sub', 'summary', 'sup', 'table',
    'tbody', 'td', 'tfoot', 'th', 'thead', 'time', 'tr', 'tt', 'u', 'ul', 'var', 'video', 'wbr',
}
_GENERIC_ATTRS = {'class', 'style', 'id', 'title', 'align', 'valign', 'width', 'height', 'dir',
                  'lang', 'color', 'bgcolor', 'border'}
_ALLOWED_ATTRS = {
    '*': _GENERIC_ATTRS,
    'a': {'href', 'target', 'name'},
    'img': {'src', 'alt'},
    'iframe': {'src', 'frameborder', 'allowfullscreen', 'scrolling'},
    'video': {'src', 'controls', 'poster', 'loop', 'muted'},
    'audio': {'src', 'controls', 'loop'},
    'source': {'src', 'type'},
    'td': {'colspan', 'rowspan'},
    'th': {'colspan', 'rowspan', 'scope'},
    'table': {'cellpadding', 'cellspacing', 'summary'},
    'col': {'span'},
    'colgroup': {'span'},
    'ol': {'start', 'type'},
    'time': {'datetime'},
    'font': {'face', 'size'},
}


def _clean_with_nh3(value):
    import nh3
    return nh3.clean(
        value,
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRS,
        url_schemes={'http', 'https', 'mailto', 'tel'},
        link_rel=None,
    )


def sanitize_html(value):
    '''
    HTML seguro para pintarlo en el visor. Devuelve (html, cambiado).

    Si no trae nada peligroso se devuelve tal cual (sin re-serializar, para no alterar el contenido
    que ya hay). Si lo trae, se limpia con nh3 conservando etiquetas, estilos e iframes http(s);
    sin nh3 (Python 3.6), con la limpieza de los paquetes de proyecto.
    '''
    if not isinstance(value, str) or not value or not _DANGEROUS.search(value):
        return value, False
    try:
        return _clean_with_nh3(value), True
    except ImportError:
        pass
    except Exception:  # noqa: BLE001 (HTML que nh3 no acepta: se prueba la otra limpieza)
        logger.warning('detailed_info: nh3 no ha podido limpiar el HTML', exc_info=True)
    from gvsigol_core.project_package.safety import sanitize_detailed_info_html
    return sanitize_detailed_info_html(value)


# ── Ficha guiada ─────────────────────────────────────────────────────────────

def _text(value, limit):
    if value is None:
        return ''
    value = str(value).replace('\r\n', '\n').replace('\r', '\n').strip()
    return value[:limit]


def _line(value, limit=MAX_TEXT):
    return _SPACES.sub(' ', _text(value, limit))


def normalize(raw):
    '''
    Ficha guiada normalizada (dict) a partir del JSON guardado o enviado, o None si no hay ficha.
    Se descarta todo lo que no se conoce; los valores inválidos quedan vacíos.
    '''
    if not raw:
        return None
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(data, dict):
        return None
    mode = data.get('mode')
    if mode not in MODES:
        mode = GUIDED
    updated = _line(data.get('updated'), 10)
    frequency = data.get('frequency')
    url = _line(data.get('url'))
    fields = []
    seen = set()
    raw_fields = data.get('fields')
    if isinstance(raw_fields, list):
        for item in raw_fields[:MAX_FIELDS]:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '')
            if not _FIELD_NAME.match(name) or name in seen:
                continue
            seen.add(name)
            fields.append({
                'name': name,
                'description': _line(item.get('description'), MAX_FIELD_DESCRIPTION),
                'show': item.get('show', True) is not False,
            })
    return {
        'v': 1,
        'mode': mode,
        'description': _text(data.get('description'), MAX_DESCRIPTION),
        'source': _line(data.get('source')),
        'license': _line(data.get('license'), 100),
        'updated': updated if _DATE.match(updated) else '',
        'frequency': frequency if frequency in FREQUENCIES else '',
        'contact': _line(data.get('contact'), 200),
        'url': url if _URL.match(url) else '',
        'fields': fields,
    }


def to_json(data):
    '''Texto para Layer.detailed_info (None si no hay ficha).'''
    return json.dumps(data, ensure_ascii=False) if data else None


def is_guided(data):
    return bool(data) and data.get('mode') == GUIDED


def guided_has_content(data):
    if not is_guided(data):
        return False
    if any(data.get(k) for k in ('description', 'source', 'license', 'updated', 'frequency',
                                 'contact', 'url')):
        return True
    return any(f.get('show') and f.get('description') for f in data.get('fields') or [])


def _layer_conf(layer):
    import ast
    conf = getattr(layer, 'conf', None) if layer is not None else None
    if isinstance(conf, str):
        try:
            conf = ast.literal_eval(conf) if conf else {}
        except Exception:  # noqa: BLE001
            conf = {}
    return conf if isinstance(conf, dict) else {}


def field_titles(layer, language=None):
    '''{nombre: título} de los campos de la capa en ese idioma (o el activo), desde layer.conf.'''
    from django.utils import translation
    lang = (language or translation.get_language() or 'es').split('-')[0]
    titles = {}
    for f in _layer_conf(layer).get('fields') or []:
        if not isinstance(f, dict) or not f.get('name'):
            continue
        title = f.get('title-' + lang) or f.get('title-es') or f.get('title-en') or f['name']
        titles[f['name']] = str(title)
    return titles


def frequency_label(code):
    from django.utils.translation import pgettext
    labels = {
        'continual': pgettext('update frequency', 'Continual'),
        'daily': pgettext('update frequency', 'Daily'),
        'weekly': pgettext('update frequency', 'Weekly'),
        'monthly': pgettext('update frequency', 'Monthly'),
        'quarterly': pgettext('update frequency', 'Quarterly'),
        'biannually': pgettext('update frequency', 'Twice a year'),
        'annually': pgettext('update frequency', 'Yearly'),
        'asNeeded': pgettext('update frequency', 'As needed'),
        'irregular': pgettext('update frequency', 'Irregular'),
        'notPlanned': pgettext('update frequency', 'Not planned'),
    }
    return labels.get(code, '')


def format_date(value):
    '''Fecha AAAA-MM-DD en el formato corto del idioma activo (o tal cual si no es válida).'''
    import datetime
    from django.utils import formats
    try:
        day = datetime.datetime.strptime(value, '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return value or ''
    return formats.date_format(day, 'SHORT_DATE_FORMAT')


def _link(match):
    url = match.group(1)
    trail = ''
    while url and url[-1] in '.,;:!?)':
        trail = url[-1] + trail
        url = url[:-1]
    return '<a href="{0}" target="_blank" rel="noopener noreferrer">{0}</a>{1}'.format(url, trail)


def description_html(text):
    '''Texto de la descripción → HTML: párrafos (línea en blanco), saltos de línea y enlaces http(s).'''
    paragraphs = [p.strip() for p in re.split(r'\n\s*\n', text or '') if p.strip()]
    out = []
    for p in paragraphs:
        escaped = html_lib.escape(p, quote=True)
        escaped = _AUTOLINK.sub(_link, escaped)
        out.append('<p>{}</p>'.format(escaped.replace('\n', '<br>')))
    return '\n'.join(out)


def meta_rows(data):
    '''[(etiqueta, valor en HTML)] del origen de los datos, en el idioma activo.'''
    from django.utils.translation import pgettext
    esc = lambda v: html_lib.escape(v, quote=True)  # noqa: E731
    rows = []
    if data.get('source'):
        rows.append((pgettext('detailed info', 'Source'), esc(data['source'])))
    if data.get('license'):
        rows.append((pgettext('detailed info', 'License'), esc(data['license'])))
    updated = format_date(data['updated']) if data.get('updated') else ''
    frequency = frequency_label(data.get('frequency'))
    if updated or frequency:
        value = ' · '.join(esc(v) for v in (updated, frequency) if v)
        rows.append((pgettext('detailed info', 'Updated'), value))
    contact = data.get('contact')
    if contact:
        value = esc(contact)
        if _EMAIL.match(contact):
            value = '<a href="mailto:{0}">{0}</a>'.format(value)
        rows.append((pgettext('detailed info', 'Contact'), value))
    if data.get('url'):
        rows.append((pgettext('detailed info', 'More information'),
                     '<a href="{0}" target="_blank" rel="noopener noreferrer">{0}</a>'.format(esc(data['url']))))
    return rows


def visible_fields(data, layer=None, language=None):
    '''[{name, title, description}] de los campos marcados para mostrar, con el título de la capa.'''
    titles = field_titles(layer, language)
    out = []
    for f in (data or {}).get('fields') or []:
        if not f.get('show'):
            continue
        out.append({'name': f['name'], 'title': titles.get(f['name']) or f['name'],
                    'description': f.get('description') or ''})
    return out


def render_html(data, layer=None, language=None):
    '''HTML de una ficha guiada (para Layer.detailed_info_html), en el idioma activo.'''
    from django.utils.translation import pgettext
    if not is_guided(data):
        return ''
    esc = lambda v: html_lib.escape(v, quote=True)  # noqa: E731
    parts = ['<div class="gol-detailed-info">']
    desc = description_html(data.get('description'))
    if desc:
        parts.append(desc)
    rows = meta_rows(data)
    if rows:
        parts.append('<dl class="gol-detailed-info__meta">')
        for label, value in rows:
            parts.append('<dt>{}</dt><dd>{}</dd>'.format(esc(label), value))
        parts.append('</dl>')
    fields = visible_fields(data, layer, language)
    if fields:
        parts.append('<h3>{}</h3>'.format(esc(pgettext('detailed info', 'Fields'))))
        parts.append('<dl class="gol-detailed-info__fields">')
        for f in fields:
            parts.append('<dt>{}</dt>'.format(esc(f['title'])))
            if f['description']:
                parts.append('<dd>{}</dd>'.format(esc(f['description'])))
        parts.append('</dl>')
    parts.append('</div>')
    return '\n'.join(parts)


# ── ¿Hay algo que enseñar? ───────────────────────────────────────────────────

def _norm_text(value):
    return _SPACES.sub(' ', html_lib.unescape(_TAGS.sub(' ', value or ''))).strip().casefold()


def _sample_strings():
    strings = set(s.casefold() for s in _SAMPLE_TITLES + _SAMPLE_DESCRIPTIONS)
    try:
        from django.conf import settings
        from django.utils import translation
        for code, _name in getattr(settings, 'LANGUAGES', []):
            with translation.override(code):
                strings.add(translation.gettext('Layer title').casefold())
                strings.add(translation.gettext('Layer description').casefold())
    except Exception:  # noqa: BLE001 (sin traducciones se usan las fijas)
        pass
    return sorted(strings, key=len, reverse=True)


def html_has_content(value):
    '''False si el HTML está vacío, es «null» o solo es el ejemplo del formulario.'''
    if not isinstance(value, str) or not value.strip() or value.strip() == 'null':
        return False
    if _MEDIA.search(value):
        return True
    text = _norm_text(value)
    if not text:
        return False
    for sample in _sample_strings():
        text = text.replace(sample, ' ')
    return bool(text.strip())


# ── Almacenamiento (tabla LayerDetailedInfo, uno a uno con la capa) ──────────

def get_data(layer):
    '''Ficha guiada de la capa en JSON, o None si no tiene (o la capa aún no está guardada).'''
    try:
        sheet = layer.detailed_info_sheet
    except Exception:  # RelatedObjectDoesNotExist, capa sin guardar
        return None
    return getattr(sheet, 'data', None) if sheet is not None else None


def save_data(layer, data_json):
    '''
    Guarda la ficha de una capa ya guardada. Con None no hace nada (se conserva la que hubiera).
    Nunca rompe el guardado de la capa: los errores se registran.
    '''
    if not data_json or layer is None or getattr(layer, 'pk', None) is None:
        return
    try:
        from .models import LayerDetailedInfo
        if get_data(layer) == data_json:
            return
        LayerDetailedInfo.objects.update_or_create(layer=layer, defaults={'data': data_json})
    except Exception:
        logger.exception('Detailed info: cannot save the sheet of layer %s', getattr(layer, 'pk', None))


def has_content(layer):
    '''¿La capa tiene información detallada que enseñar en el visor? (activada y con contenido real)'''
    if not getattr(layer, 'detailed_info_enabled', False):
        return False
    data = normalize(get_data(layer))
    if is_guided(data):
        return guided_has_content(data)
    return html_has_content(getattr(layer, 'detailed_info_html', None))


# ── Salidas (API del visor, visor clásico) ───────────────────────────────────

def viewer_payload(layer, language=None):
    '''
    Lo que reciben los visores de una capa, en ese idioma (o el activo):
    {'enabled': bool, 'html': str, 'sheet': dict o None}.

    - enabled: solo si está activada y tiene contenido real (no vacía ni el HTML de ejemplo).
    - html: HTML limpio (el de la ficha guiada se genera de nuevo, con los títulos del idioma).
      Es lo que muestran los visores actuales; vacío si no hay nada que enseñar.
    - sheet: ficha guiada estructurada para la ventana con pestañas, o None (modo HTML):
      {mode, description, description_html, meta: [{label, value_html}], fields: [{name, title, description}]}.
    Nunca lanza: ante un error, la capa sale sin información detallada.
    '''
    empty = {'enabled': False, 'html': '', 'sheet': None}
    try:
        if not has_content(layer):
            return empty
        from django.utils import translation
        lang = re.split(r'[-_,;]', language or translation.get_language() or 'es')[0].strip() or 'es'
        data = normalize(get_data(layer))
        with translation.override(lang):
            if is_guided(data):
                return {
                    'enabled': True,
                    'html': render_html(data, layer, lang),
                    'sheet': {
                        'mode': GUIDED,
                        'description': data.get('description') or '',
                        'description_html': description_html(data.get('description')),
                        'meta': [{'label': label, 'value_html': value} for label, value in meta_rows(data)],
                        'fields': visible_fields(data, layer, lang),
                    },
                }
        clean, _changed = sanitize_html(getattr(layer, 'detailed_info_html', None))
        return {'enabled': True, 'html': clean or '', 'sheet': None}
    except Exception:
        logger.exception('Detailed info: cannot build the viewer payload of layer %s', getattr(layer, 'pk', None))
        return empty


# ── Formulario de administración ─────────────────────────────────────────────

# Licencias que se proponen (el campo admite cualquier texto)
LICENSE_SUGGESTIONS = ('CC BY 4.0', 'CC BY-SA 4.0', 'CC BY-NC 4.0', 'CC0 1.0', 'ODbL 1.0',
                       'Open Government Licence', 'Dominio público')

# Campos que no se proponen para mostrar (claves internas)
_INTERNAL_FIELDS = ('ogc_fid', 'gid', 'fid', 'id', 'objectid', 'feature_id')


def frequency_choices():
    return [(code, frequency_label(code)) for code in FREQUENCIES]


def _form_fields(layer, data, language=None):
    '''Filas de la tabla de campos: los de la capa (en su orden) con lo guardado en la ficha.'''
    saved = {f['name']: f for f in (data or {}).get('fields') or []}
    titles = field_titles(layer, language)
    rows = []
    for f in _layer_conf(layer).get('fields') or []:
        if not isinstance(f, dict) or not _FIELD_NAME.match(str(f.get('name') or '')):
            continue
        name = f['name']
        if name in saved:
            show, description = bool(saved[name].get('show')), saved[name].get('description') or ''
        else:
            show = name.lower() not in _INTERNAL_FIELDS and f.get('visible', True) is not False
            description = ''
        rows.append({'name': name, 'title': titles.get(name) or name,
                     'description': description, 'show': show})
    return rows


def form_context(layer=None, posted=None, language=None):
    '''
    Datos del bloque «Información detallada» de los formularios de capa (alta, creación, edición).
    posted: el campo detailed_info del POST, para no perder lo escrito si el formulario vuelve con errores.
    El modo inicial es el de la ficha guardada; sin ficha, «HTML avanzado» si la capa ya tiene HTML
    propio (se conserva tal cual) y «ficha guiada» si no tiene nada o solo el ejemplo.
    '''
    data = normalize(posted) if posted else None
    if data is None and layer is not None and getattr(layer, 'pk', None):
        data = normalize(get_data(layer))
    if data is None:
        html = getattr(layer, 'detailed_info_html', None) if layer is not None else None
        data = normalize({'mode': HTML if html_has_content(html) else GUIDED})
    initial = dict(data)
    initial['fields'] = _form_fields(layer, data, language) if layer is not None else []
    return {
        'initial': initial,
        'frequencies': frequency_choices(),
        'licenses': LICENSE_SUGGESTIONS,
        'abstract': (getattr(layer, 'abstract', None) or '') if layer is not None else '',
        'has_layer_fields': bool(initial['fields']),
        'max_description': MAX_DESCRIPTION,
    }


# ── Formularios ──────────────────────────────────────────────────────────────

def from_post(post, layer=None):
    '''
    Valores del formulario: (activada, título del botón, html, ficha en JSON o None).

    - Sin «detailed_info» en el POST (formularios anteriores, capas externas): como siempre,
      con el HTML limpio si trae algo peligroso; la ficha guiada que tuviera la capa se conserva.
    - Ficha guiada: el HTML se genera a partir de ella.
    - «HTML avanzado»: se guarda el HTML (limpio) y la ficha queda en modo HTML.
    '''
    enabled = post.get('detailed_info_enabled') is not None
    button_title = post.get('detailed_info_button_title')
    raw_html = post.get('detailed_info_html')
    current = get_data(layer) if layer is not None else None

    if 'detailed_info' not in post:
        clean, _changed = sanitize_html(raw_html)
        return enabled, button_title, clean, current

    data = normalize(post.get('detailed_info'))
    if data is None:
        clean, _changed = sanitize_html(raw_html)
        return enabled, button_title, clean, current
    if is_guided(data):
        return enabled, button_title, render_html(data, layer), to_json(data)
    clean, _changed = sanitize_html(raw_html)
    return enabled, button_title, clean, to_json(data)
