"""
PDF de un manual del centro de documentación (WeasyPrint).

Junta en un documento las páginas del manual que ve el usuario, en su idioma: portada, índice con números de página, un capítulo por página y los enlaces entre
páginas del manual convertidos en enlaces internos del PDF.

- WeasyPrint no hace peticiones de red: las imágenes se leen del repositorio
  (docs_center.locate_file) y cualquier otra URL se rechaza.
- El PDF se guarda en MEDIA_ROOT/restricted/docs/_pdf y solo se regenera cuando cambia algo de lo
  que lleva (texto, imágenes, páginas visibles o las plantillas).
- La maquetación es la de los PDF de la web pública (T21): la plantilla gvSIG/pdf de gvsig_doc
  (manual.html, manual.css, pdf.yml con colores y textos, logos y fuentes), que llega en el paquete
  de manuales junto a manuales.yml. Se procesa con un motor de plantillas de Django propio, sin
  las de las apps.
- Las imágenes anchas o pesadas se reducen al cargarlas (como en la web pública).
- Marca: la de gvSIG Online (pdf.yml) salvo que la instalación traiga docs/personalizacion/marca.yml
  con nombre, subtítulo, logo o colores (T38). Las capturas del cliente llegan por locate_file.
- WeasyPrint se importa al generar: sin él (o sin Pango en la imagen), o sin la plantilla,
  available() es False y el lector se queda con «Imprimir».
"""
import glob
import hashlib
import html
import io
import logging
import mimetypes
import os
import posixpath
import re
import threading
from datetime import datetime, timezone as dt_timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

import yaml
from django.conf import settings
from django.template import Context, Engine
from django.utils import timezone
from django.utils.text import slugify

from gvsigol_core import docs_center as dc

logger = logging.getLogger('gvsigol')

# Plantilla del PDF dentro de la documentación central (gvSIG/pdf de gvsig_doc)
TEMPLATE_DIRNAME = 'pdf'
HTML_TEMPLATE = 'manual.html'
CSS_TEMPLATE = 'manual.css'
CONFIG_NAME = 'pdf.yml'

# Los cambios en la plantilla regeneran el PDF solos. Subir solo si cambia cómo se prepara el
# HTML en este módulo (id, enlaces, imágenes…).
LAYOUT_VERSION = '3'

# Reducción de imágenes, la misma que en la web pública (gvsig_doc/scripts/build_pdfs.py)
IMAGE_MAX_WIDTH = 1200
IMAGE_JPEG_FROM = 100000
IMAGE_JPEG_QUALITY = 85

_available: Optional[bool] = None
_locks: Dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()

_ID_RE = re.compile(r'\sid="([^"]+)"')
_HREF_RE = re.compile(r'\shref="([^"]*)"')
_HEADERLINK_RE = re.compile(r'<a\b[^>]*class="headerlink"[^>]*>.*?</a>', re.S)


def template_dir() -> Optional[str]:
    """Carpeta de la plantilla del PDF (en la documentación central), o None si no está."""
    root = dc.central_root()
    if not root:
        return None
    folder = os.path.realpath(os.path.join(root, TEMPLATE_DIRNAME))
    ok = all(os.path.isfile(os.path.join(folder, n)) for n in (HTML_TEMPLATE, CSS_TEMPLATE, CONFIG_NAME))
    return folder if ok else None


def available() -> bool:
    """¿Se puede generar el PDF? (WeasyPrint y Pango instalados, y la plantilla en el paquete)."""
    if template_dir() is None:
        return False
    global _available
    if _available is None:
        try:
            import weasyprint  # noqa: F401  (falla con OSError si falta Pango)
            _available = True
        except Exception:
            logger.info('WeasyPrint no disponible: los manuales no se pueden descargar en PDF')
            _available = False
    return _available


def _pdf_dir() -> str:
    return os.path.join(settings.MEDIA_ROOT, 'restricted', 'docs', '_pdf')


def _lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


# --------------------------------------------------------------------------------------------
# Qué lleva el PDF y su huella (para la caché)
# --------------------------------------------------------------------------------------------

def _chapters(manual: dc.Manual, pages: List[dc.Page], lang: str):
    """[(página, RenderedPage, versión)] de las páginas que existen en algún idioma."""
    chapters = []
    for page in pages:
        text, used_lang, version = dc.page_source(manual, page, lang)
        if text is None:
            continue
        rendered = dc.render(manual, page, lang)
        if rendered is None:
            continue
        images = []
        for rel, _alt in dc.referenced_images(text, used_lang):
            located = dc.locate_file(manual.app, rel)
            images.append((rel, os.path.getmtime(located) if located else 0))
        chapters.append((page, rendered, (page.slug, used_lang, version, tuple(images))))
    return chapters


def _fingerprint(manual: dc.Manual, lang: str, base_url: str, labels: Dict[str, str], chapters,
                 template: str, style: dict, custom: Optional[dc.Personalization]) -> str:
    data = repr((LAYOUT_VERSION, _template_version(template), manual.app, manual.slug, lang, base_url, sorted(labels.items()),
                 sorted(style.items()), custom.version() if custom else (),
                 dc.text_for(manual.title, lang), dc.text_for(manual.description, lang),
                 [c[2] for c in chapters]))
    return hashlib.sha1(data.encode('utf-8')).hexdigest()[:16]


# --------------------------------------------------------------------------------------------
# HTML del documento
# --------------------------------------------------------------------------------------------

def _anchor(slug: str, fragment: str = '') -> str:
    return 'p-%s--%s' % (slug, fragment) if fragment else 'p-%s' % slug


def _chapter_html(page: dc.Page, rendered: dc.RenderedPage, page_urls: Dict[str, str], site_root: str) -> str:
    """HTML de una página con los id prefijados (únicos en todo el PDF) y los enlaces resueltos:
    a otra página del manual → enlace interno; a otra dirección del sitio → URL absoluta."""
    body = _HEADERLINK_RE.sub('', rendered.html)
    body = _ID_RE.sub(lambda m: ' id="%s"' % _anchor(page.slug, m.group(1)), body)

    def link(match):
        href = html.unescape(match.group(1))
        if href == '#':
            target = href
        elif href.startswith('#'):
            target = '#' + _anchor(page.slug, href[1:])
        else:
            path, _, fragment = href.partition('#')
            if path in page_urls:
                target = '#' + _anchor(page_urls[path], fragment)
            elif path.startswith('/'):
                target = site_root + href
            else:
                target = href
        return ' href="%s"' % html.escape(target, quote=True)

    return _HREF_RE.sub(link, body)


def _engine(template: str) -> Engine:
    """Motor solo con la carpeta de la plantilla: sin las plantillas de las apps ni sus librerías."""
    return Engine(dirs=[template], app_dirs=False, autoescape=True)


def _config(template: str) -> dict:
    with open(os.path.join(template, CONFIG_NAME), encoding='utf-8') as f:
        return yaml.safe_load(f) or {}


def _labels(config: dict, lang: str) -> Dict[str, str]:
    """Textos de la plantilla en el idioma (o en una variante suya, o en español)."""
    texts = config.get('textos') or {}
    labels = dict(texts.get(dc.SOURCE_LANG) or {})
    for code in reversed(dc.lang_codes(lang)):
        labels.update(texts.get(code) or {})
    return labels


def _file_uri(template: str, name) -> str:
    return Path(template, str(name)).as_uri() if name else ''


def _style(config: dict, template: str, lang: str, site_name: str, custom: Optional[dc.Personalization]) -> dict:
    """Nombre, subtítulo, logos y colores de la portada y la cabecera: los de pdf.yml (gvSIG Online)
    con lo que traiga marca.yml encima. El logo del cliente solo si está en marca.yml (T38)."""
    brand = custom.brand() if custom else {}
    colors = brand.get('colores') or {}
    logo = Path(brand['logo']).as_uri() if brand.get('logo') else ''
    header_logo = Path(brand['logo_cabecera']).as_uri() if brand.get('logo_cabecera') else logo
    return {
        'site': dc.text_for(brand['nombre'], lang) if brand.get('nombre') else site_name,
        'subtitle': dc.text_for(brand['subtitulo'], lang) if brand.get('subtitulo') else '',
        'logo': logo or _file_uri(template, config.get('logo')),
        'header_logo': header_logo or _file_uri(template, config.get('header_logo')),
        'color': colors.get('principal') or config.get('color') or '#54718c',
        'color_dk': colors.get('oscuro') or config.get('color_dk') or '#3e5974',
    }


_IMG_TAG_RE = re.compile(r'<img\b[^>]*>')
_IMG_SRC_RE = re.compile(r'(\ssrc=")([^"]*)(")')


def _front_pages(custom: Optional[dc.Personalization], manual: dc.Manual, lang: str) -> List[dict]:
    """Páginas preliminares de la personalización (paginas/<idioma>/*.md), en HTML, para ir tras la
    portada. Sus imágenes, relativas al .md y dentro de la carpeta de personalización."""
    if custom is None:
        return []
    used_lang, files = custom.front_pages(manual.path, lang)
    if not files:
        return []
    import markdown
    pages = []
    for _name, path in files:
        try:
            with open(path, encoding='utf-8') as f:
                text = f.read()
        except (OSError, UnicodeDecodeError) as e:
            logger.warning('%s: no se puede leer (%s); el PDF sale sin esa página', path, e)
            continue
        body = dc.sanitize(markdown.markdown(text, extensions=['attr_list', 'tables', 'sane_lists'],
                                             output_format='html'))
        folder = os.path.relpath(os.path.dirname(path), custom.folder).replace(os.sep, '/')

        def image(match, path=path, folder=folder):
            src = _IMG_SRC_RE.search(match.group(0))
            target = html.unescape(src.group(2)) if src else ''
            located = custom.file(posixpath.join(folder, target)) if target and '://' not in target else None
            if not located:
                logger.warning('%s: imagen «%s» no encontrada en la carpeta de personalización', path, target)
                return ''
            return _IMG_SRC_RE.sub(lambda m: m.group(1) + html.escape(Path(located).as_uri()) + m.group(3),
                                   match.group(0), count=1)

        pages.append({'lang': used_lang, 'html': _IMG_TAG_RE.sub(image, body)})
    return pages


def _document_html(manual: dc.Manual, lang: str, site_root: str, labels: Dict[str, str], chapters,
                   template: str, style: dict, front_pages: List[dict]) -> str:
    page_urls = {dc.page_url(manual, page): page.slug for page, _r, _v in chapters}
    return _engine(template).get_template(HTML_TEMPLATE).render(Context({
        'lang': lang,
        'title': dc.text_for(manual.title, lang),
        'description': dc.text_for(manual.description, lang),
        'site': style['site'],
        'subtitle': style['subtitle'],
        'version': '',
        'updated': labels['updated'],
        'labels': labels,
        'logo': style['logo'],
        'front_pages': front_pages,
        'chapters': [{
            'anchor': _anchor(page.slug),
            'lang': rendered.lang,
            'title': rendered.title,
            'html': _chapter_html(page, rendered, page_urls, site_root),
            'sections': [{'anchor': _anchor(page.slug, t['id']), 'name': t['name']}
                         for t in rendered.toc if t.get('level') == 2],
        } for page, rendered, _v in chapters],
    }))


def _stylesheet(lang: str, labels: Dict[str, str], template: str, style: dict) -> str:
    return _engine(template).get_template(CSS_TEMPLATE).render(Context({
        'lang': lang, 'labels': labels, 'color': style['color'], 'color_dk': style['color_dk'],
        'header_logo': style['header_logo'],
    }))


def _template_version(template: str) -> tuple:
    """Ruta y fecha de los ficheros de la plantilla: si cambian (al instalar otro paquete de
    manuales), cambia la huella y el PDF guardado se regenera."""
    return tuple((name, os.path.getmtime(os.path.join(template, name)))
                 for name in sorted(os.listdir(template)) if os.path.isfile(os.path.join(template, name)))


# --------------------------------------------------------------------------------------------
# Recursos: solo imágenes y fuentes de docs/ de la app del manual y de la plantilla, nunca la red
# --------------------------------------------------------------------------------------------

# Lo único que el PDF puede cargar. Sin EPS ni PostScript: WeasyPrint < 70 los pasa a Ghostscript
# (CVE-2026-106443; la imagen no lo tiene, pero no se depende de eso).
_FETCH_TYPES = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.woff', '.woff2', '.ttf', '.otf'}


def _reduced(data: bytes) -> bytes:
    """La imagen reducida para el PDF (más de IMAGE_MAX_WIDTH px de ancho → ese ancho; PNG sin
    transparencia de más de IMAGE_JPEG_FROM bytes → JPEG), o la original si no se gana nada."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        fmt = im.format
        if fmt not in ('PNG', 'JPEG'):
            return data
        im.load()
    except Exception:
        return data
    resized = im.width > IMAGE_MAX_WIDTH
    if resized:
        im = im.resize((IMAGE_MAX_WIDTH, round(im.height * IMAGE_MAX_WIDTH / im.width)), Image.LANCZOS)
    alpha = im.mode in ('RGBA', 'LA') or (im.mode == 'P' and 'transparency' in im.info)
    buf = io.BytesIO()
    if not alpha and len(data) > IMAGE_JPEG_FROM:
        im.convert('RGB').save(buf, 'JPEG', quality=IMAGE_JPEG_QUALITY, optimize=True)
    else:
        if fmt == 'PNG':
            im.save(buf, 'PNG', optimize=True)
        else:
            im.convert('RGB').save(buf, 'JPEG', quality=IMAGE_JPEG_QUALITY, optimize=True)
    out = buf.getvalue()
    return out if resized or len(out) < len(data) else data


def _url_fetcher(manual: dc.Manual, template: str, extra_dirs: Tuple[str, ...] = ()):
    """Se pasa al documento y también a la hoja de estilos: si la hoja usara el de por defecto,
    podría cargar cualquier URL (CVE-2026-55073, corregido en WeasyPrint 70, que pide Python 3.10).
    Admite las URL de ficheros de la app del manual y las file:// de la carpeta de la plantilla (y de
    extra_dirs: la personalización de la instalación, por su logo)."""
    roots = [os.path.realpath(d) + os.sep for d in (template,) + tuple(extra_dirs)]
    prefix = dc.file_url(manual.app, 'x')[:-1]

    def fetch(url, timeout=10, ssl_context=None, http_headers=None):
        parts = urlsplit(url)
        path = unquote(parts.path)
        if os.path.splitext(path)[1].lower() not in _FETCH_TYPES:
            raise ValueError('tipo de recurso no permitido en el PDF: %s' % url)
        if parts.scheme == 'file':
            located = os.path.realpath(path)
            if not any(located.startswith(root) for root in roots) or not os.path.isfile(located):
                raise ValueError('recurso no permitido en el PDF: %s' % url)
        elif path.startswith(prefix):
            located = dc.locate_file(manual.app, dc.safe_relpath(path[len(prefix):]))
            if located is None:
                raise ValueError('recurso no encontrado: %s' % url)
        else:
            raise ValueError('recurso no permitido en el PDF: %s' % url)
        with open(located, 'rb') as f:
            data = f.read()
        mime_type = mimetypes.guess_type(located)[0]
        if mime_type in ('image/png', 'image/jpeg'):
            data = _reduced(data)
            mime_type = 'image/jpeg' if data[:3] == b'\xff\xd8\xff' else 'image/png'
        return {'string': data, 'mime_type': mime_type, 'redirected_url': url}

    return fetch


# --------------------------------------------------------------------------------------------
# Entrada
# --------------------------------------------------------------------------------------------

def manual_pdf(manual: dc.Manual, pages: List[dc.Page], lang: str, site_root: str,
               site_name: str) -> Optional[Tuple[str, str]]:
    """(ruta del PDF, nombre para descargarlo) o None si el manual no tiene páginas o no hay plantilla.

    site_root: raíz absoluta del sitio (https://host), para las imágenes y los enlaces.
    site_name: nombre de la instalación, en la portada.
    """
    site_root = site_root.rstrip('/')
    template = template_dir()
    if template is None:
        return None
    chapters = _chapters(manual, pages, lang)
    if not chapters:
        return None
    config = _config(template)
    newest = max(max([c[2][2]] + [ts for _rel, ts in c[2][3]]) for c in chapters)
    labels = _labels(config, lang)
    custom = dc.personalization()
    style = _style(config, template, lang, site_name, custom)
    labels = dict(labels, site=style['site'], updated=str(labels.get('updated', '{date}')).format(
        date=datetime.fromtimestamp(newest).strftime(str(labels.get('date_format') or '%d/%m/%Y'))))
    digest = _fingerprint(manual, lang, site_root, labels, chapters, template, style, custom)

    # Cada combinación de páginas visibles (según el rol) tiene su propio PDF
    scope = hashlib.sha1(','.join(c[0].slug for c in chapters).encode('utf-8')).hexdigest()[:6]
    prefix = '%s-%s-%s-%s-' % (manual.app, manual.slug, slugify(lang), scope)
    path = os.path.join(_pdf_dir(), prefix + digest + '.pdf')
    # La fecha y hora del último cambio en el nombre: dos descargas de versiones distintas no se
    # confunden en la carpeta de descargas
    stamp = timezone.localtime(datetime.fromtimestamp(newest, tz=dt_timezone.utc)).strftime('%Y%m%d-%H%M')
    filename = '%s-%s.pdf' % (slugify(dc.text_for(manual.title, lang)) or manual.slug, stamp)
    if os.path.isfile(path):
        return path, filename

    with _lock(prefix):
        if os.path.isfile(path):
            return path, filename
        from weasyprint import CSS, HTML
        from weasyprint.text.fonts import FontConfiguration
        os.makedirs(_pdf_dir(), exist_ok=True)
        document = _document_html(manual, lang, site_root, labels, chapters, template, style,
                                  _front_pages(custom, manual, lang))
        tmp = path + '.tmp'
        fetcher = _url_fetcher(manual, template, (custom.folder,) if custom else ())
        # La misma FontConfiguration en la hoja y en write_pdf: si no, no se cargan las @font-face
        fonts = FontConfiguration()
        stylesheet = CSS(string=_stylesheet(lang, labels, template, style), base_url=Path(template).as_uri() + '/',
                         url_fetcher=fetcher, font_config=fonts)
        HTML(string=document, base_url=site_root + '/', url_fetcher=fetcher).write_pdf(
            tmp, stylesheets=[stylesheet], font_config=fonts)
        os.replace(tmp, path)
        # Versiones anteriores de ese manual e idioma
        for old in glob.glob(os.path.join(_pdf_dir(), glob.escape(prefix) + '*.pdf')):
            if old != path:
                try:
                    os.remove(old)
                except OSError:
                    pass
    return path, filename
