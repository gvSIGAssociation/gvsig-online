"""
Centro de documentación: manuales en Markdown dentro de cada paquete.

Hay dos fuentes de manuales:

- la documentación central (repositorio gvsig_doc, la misma que se publica en
  docs.gvsig-services.com): ``<DOCS_ROOT>/manuales.yml`` y las páginas en
  ``<DOCS_ROOT>/docs/<idioma>/<path>/``. Cada manual declara la app a la que pertenece y solo
  aparece si esa app está instalada;
- la carpeta ``docs/`` de cada app (el core, un plugin o una app de proyecto) con su manifiesto
  ``docs.yml`` (convención descrita en ``gvsigol_core/docs/docs.yml``, que no trae manuales), para manuales que no se
  publican (p. ej. plugins de proyectos restringidos).

Si un manual (app + slug) está en las dos, manda el central. Este módulo localiza los manuales,
decide quién puede verlos, elige el idioma y convierte las páginas a HTML limpio con los enlaces
ya resueltos.

Una app de proyecto puede traer ``docs/personalizacion/`` (fase 7, T22–T24 y T38): ``marca.yml`` y
logo para el PDF, y capturas que sustituyen a las de los manuales centrales (ver Personalization).

No depende de la petición salvo para el usuario y el idioma: las vistas están en ``views_docs``.
Markdown y nh3 se importan al convertir una página: si faltan en la imagen, solo falla el lector,
no las vistas del core que importan este módulo.
"""
import logging
import os
import posixpath
import re
import threading
from collections import OrderedDict
from typing import Dict, List, Optional, Tuple
from xml.etree import ElementTree

import yaml
from django.apps import apps
from django.conf import settings
from django.urls import reverse

logger = logging.getLogger('gvsigol')

DOCS_DIRNAME = 'docs'
MANIFEST_NAME = 'docs.yml'
CENTRAL_MANIFEST_NAME = 'manuales.yml'
# Idioma en que se escriben los manuales: el de los textos sin traducir de los manifiestos y
# el último recurso si una página no existe en ningún otro idioma instalado.
SOURCE_LANG = 'es'
AUDIENCES = ('public', 'user', 'staff', 'superuser')
FILES_SEGMENT = '_files'

_SLUG_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]*$')
_EXTERNAL_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9+.-]*:')
_H1_RE = re.compile(r'^#\s+(.+?)\s*#*\s*$')
_RAW_IMG_SRC_RE = re.compile(r'(<img\b[^>]*?\bsrc=")([^"]+)(")')


# --------------------------------------------------------------------------------------------
# Manifiestos
# --------------------------------------------------------------------------------------------

# Clases normales y no dataclasses: el core también se usa con Python 3.6 (Django 2.2)

class Page:
    def __init__(self, file: str, slug: str, audience: str):
        self.file = file            # nombre del fichero dentro de docs/<idioma>/ (p. ej. proyectos.md)
        self.slug = slug            # nombre sin .md: forma parte de la URL
        self.audience = audience

    def __repr__(self):
        return 'Page(%r)' % self.file


class Manual:
    """Un manual. Sus ficheros se nombran siempre con rutas «<idioma>/<resto>» o «assets/<resto>»
    (las mismas en las URLs _files y en las imágenes del PDF);
    resolve() las traduce a la carpeta real según de dónde venga el manual:

    - de un paquete: root es <paquete>/docs y la ruta cuelga de ahí;
    - central: root es <DOCS_ROOT>/docs y la ruta es <idioma>/<path>/<resto> (assets/<path>/<resto>).
    """
    def __init__(self, app: str, slug: str, root: str, title: Dict[str, str], description: Dict[str, str],
                 icon: str, audience: str, order: int, pages: Optional[List[Page]] = None,
                 path: str = '', repo_root: str = '', external: bool = False):
        self.app = app              # nombre de la app (gvsigol_core, gvsigol_plugin_viewer3d…)
        self.slug = slug
        self.root = root            # carpeta docs/ (del paquete o de la documentación central)
        self.path = path            # solo en los centrales: carpeta del manual dentro de docs/<idioma>/
        self.repo_root = repo_root  # raíz del repositorio que contiene root (para exportar y avisos)
        self.title = title
        self.description = description
        self.icon = icon
        self.audience = audience
        self.order = order
        self.pages = pages if pages is not None else []
        # Externo (external: true en manuales.yml): no está en el paquete; se lee en la web pública
        self.external = external

    def __repr__(self):
        return 'Manual(%r, %r%s)' % (self.app, self.slug, ', central' if self.is_central else '')

    @property
    def is_central(self) -> bool:
        return bool(self.path)

    def resolve(self, rel: Optional[str]) -> Optional[str]:
        """Ruta absoluta de «<idioma>/<resto>» (exista o no), o None si sale de la carpeta."""
        rel = safe_relpath(rel or '')
        if not rel:
            return None
        if self.is_central:
            first, _, rest = rel.partition('/')
            if not rest:
                return None
            rel = posixpath.join(first, self.path, rest)
        root = os.path.realpath(self.root)
        full = os.path.realpath(os.path.join(root, rel))
        return full if full.startswith(root + os.sep) else None

    def langs(self) -> List[str]:
        """Idiomas que tienen carpeta para este manual."""
        try:
            names = os.listdir(self.root)
        except OSError:
            return [main_lang()]
        result = []
        for name in names:
            folder = os.path.join(self.root, name, self.path) if self.is_central else os.path.join(self.root, name)
            if name != 'assets' and os.path.isdir(folder):
                result.append(name)
        return sorted(result)

    def shown_lang(self, lang: str) -> Optional[str]:
        """Idioma en que se mostrará el manual a quien usa «lang» (el primero disponible)."""
        available = self.langs()
        return next((code for code in lang_codes(lang) if code in available), None)

    def repo_path(self, rel: str) -> str:
        """Ruta de un fichero del manual dentro de su repositorio (para el ZIP y los avisos)."""
        full = self.resolve(rel) or ''
        return os.path.relpath(full, self.repo_root).replace(os.sep, '/') if full else rel

    @property
    def is_core(self) -> bool:
        return not (self.app.startswith('gvsigol_plugin_') or self.app.startswith('gvsigol_app_'))

    def page(self, slug: str) -> Optional[Page]:
        return next((p for p in self.pages if p.slug == slug), None)


def _texts(value) -> Dict[str, str]:
    """Un texto del manifiesto: una cadena (es) o un diccionario {idioma: texto}."""
    if isinstance(value, dict):
        return {str(k).lower(): str(v) for k, v in value.items() if v}
    if value:
        return {SOURCE_LANG: str(value)}
    return {}


def _audience(value, default='staff') -> str:
    value = (value or default)
    if value not in AUDIENCES:
        raise ValueError('audience «%s» no válido (%s)' % (value, ', '.join(AUDIENCES)))
    return value


def _stricter(a: str, b: str) -> str:
    return a if AUDIENCES.index(a) >= AUDIENCES.index(b) else b


def _manual_from(item: dict, app: str, root: str, path: str = '', repo_root: str = '') -> Optional[Manual]:
    slug = str(item.get('slug') or '')
    if not _SLUG_RE.match(slug):
        raise ValueError('slug de manual no válido: «%s»' % slug)
    audience = _audience(item.get('audience'))
    manual = Manual(app=app, slug=slug, root=root, title=_texts(item.get('title')) or {SOURCE_LANG: slug},
                    description=_texts(item.get('description')), icon=str(item.get('icon') or 'fa-book'),
                    audience=audience, order=int(item.get('order') or 100), path=path, repo_root=repo_root,
                    external=bool(item.get('external')) and bool(path))
    for entry in item.get('pages') or []:
        if isinstance(entry, str):
            entry = {'file': entry}
        name = str(entry.get('file') or '')
        page_slug = name[:-3] if name.endswith('.md') else ''
        if not _SLUG_RE.match(page_slug):
            raise ValueError('página no válida en %s: «%s»' % (slug, name))
        manual.pages.append(Page(file=name, slug=page_slug,
                                 audience=_stricter(_audience(entry.get('audience'), audience), audience)))
    return manual if manual.pages else None


def _parse_manifest(app: str, root: str) -> List[Manual]:
    """docs.yml de un paquete."""
    with open(os.path.join(root, MANIFEST_NAME), encoding='utf-8') as f:
        data = yaml.safe_load(f) or {}
    manuals = []
    for item in data.get('manuals') or []:
        manual = _manual_from(item, app, root, repo_root=os.path.dirname(os.path.dirname(root)))
        if manual:
            manuals.append(manual)
    return manuals


CARD_GROUPS = ('viewer', 'admin', 'plugins')

# PDF antiguos de la página de documentación y el manual en Markdown que los sustituye. Si el
# usuario ve ese manual (o una tarjeta del entorno que lo sustituye), el PDF no se muestra.
LEGACY_PDF_EQUIVALENTS = {
    'admin': ('gvsigol_core', 'admin'),
    'viewer': ('gvsigol_core', 'visor-clasico'),
    'spaviewer': ('gvsigol_core', 'visor'),
    'mobile': ('gvsigol_core', 'mapps'),
}

# Manuales que van en el apartado «Aplicación móvil» de la página de documentación
MOBILE_MANUALS = frozenset({('gvsigol_core', 'mapps')})

# Manuales de cada visor: solo se muestran si el visor está en VIEWER_UI_CHOICES
VIEWER_UI_MANUALS = {
    ('gvsigol_core', 'visor-clasico'): 'bootstrap_ui',
    ('gvsigol_core', 'visor'): 'react_spa_ui',
}


class Card:
    """Tarjeta de la página de documentación que abre un PDF de la carpeta docs/ de una app.

    Se declaran en el docs.yml de la app (normalmente la app de proyecto de un entorno):

    - en «cards», una tarjeta propia (p. ej. los manuales de un cliente);
    - en «overrides», un PDF que ocupa el lugar de la tarjeta de un manual central en Markdown
      (replaces = (app, slug) de ese manual).
    """
    def __init__(self, app: str, slug: str, root: str, title: Dict[str, str], description: Dict[str, str],
                 icon: str, audience: str, group: str, order: int, files: Dict[str, str],
                 replaces: Optional[Tuple[str, str]] = None):
        self.app = app
        self.slug = slug
        self.root = root            # carpeta docs/ de la app
        self.title = title
        self.description = description
        self.icon = icon
        self.audience = audience
        self.group = group
        self.order = order
        self.files = files          # {idioma: ruta relativa a docs/}; '*' vale para cualquier idioma
        self.replaces = replaces

    def __repr__(self):
        return 'Card(%r, %r%s)' % (self.app, self.slug, ', replaces %s/%s' % self.replaces if self.replaces else '')

    def file_for(self, lang: str) -> Tuple[Optional[str], Optional[str]]:
        """(ruta absoluta, idioma usado) del PDF en el idioma pedido o en el de respaldo."""
        candidates = [(code, self.files[code]) for code in lang_codes(lang) if code in self.files]
        if '*' in self.files:
            candidates.append((None, self.files['*']))
        candidates += [(code, rel) for code, rel in self.files.items() if code != '*']
        root = os.path.realpath(self.root)
        for code, rel in candidates:
            full = os.path.realpath(os.path.join(root, rel))
            if full.startswith(root + os.sep) and os.path.isfile(full):
                return full, code
        return None, None


def _card_files(value, where: str) -> Dict[str, str]:
    if isinstance(value, dict):
        files = {str(k).lower(): safe_relpath(str(v)) for k, v in value.items() if v}
    elif value:
        files = {'*': safe_relpath(str(value))}
    else:
        files = {}
    if not files or not all(files.values()):
        raise ValueError('fichero no válido en %s' % where)
    if not all(rel.lower().endswith('.pdf') for rel in files.values()):
        raise ValueError('solo se admiten PDF en %s' % where)
    return files


def _card_from(item: dict, app: str, root: str, replaces=None, base: Optional[Manual] = None) -> Card:
    slug = str(item.get('slug') or (replaces and '%s--%s' % replaces) or '')
    if not _SLUG_RE.match(slug):
        raise ValueError('slug de tarjeta no válido: «%s»' % slug)
    audience = _audience(item.get('audience'), base.audience if base else 'staff')
    group = str(item.get('group') or ('admin' if audience in ('staff', 'superuser') else 'viewer'))
    if group not in CARD_GROUPS:
        raise ValueError('group «%s» no válido (%s)' % (group, ', '.join(CARD_GROUPS)))
    return Card(app=app, slug=slug, root=root,
                title=_texts(item.get('title')) or (base.title if base else {SOURCE_LANG: slug}),
                description=_texts(item.get('description')) or (base.description if base else {}),
                icon=str(item.get('icon') or (base.icon if base else 'fa-file-pdf-o')),
                audience=audience, group=group, order=int(item.get('order') or (base.order if base else 100)),
                files=_card_files(item.get('file'), slug), replaces=replaces)


def _parse_cards(app: str, root: str) -> List[Card]:
    """«cards» y «overrides» del docs.yml de un paquete. Una entrada con errores se omite (con aviso
    en el log) sin afectar a las demás."""
    with open(os.path.join(root, MANIFEST_NAME), encoding='utf-8') as f:
        data = yaml.safe_load(f) or {}
    cards = []
    for kind in ('cards', 'overrides'):
        for item in data.get(kind) or []:
            try:
                if kind == 'overrides':
                    target_app, _, target_slug = str(item.get('manual') or '').partition('/')
                    if not target_app or not _SLUG_RE.match(target_slug):
                        raise ValueError('manual debe ser «<app>/<slug>»')
                    replaces = (target_app, target_slug)
                    cards.append(_card_from(item, app, root, replaces=replaces, base=find_manual(*replaces)))
                else:
                    cards.append(_card_from(item, app, root))
            except Exception:
                logger.exception('Tarjeta de documentación no válida en %s: %r', os.path.join(root, MANIFEST_NAME), item)
    return cards


def _parse_central(docs_root: str) -> List[Manual]:
    """manuales.yml de la documentación central. Un manual con errores se omite (con aviso en el
    log) sin afectar a los demás."""
    with open(os.path.join(docs_root, CENTRAL_MANIFEST_NAME), encoding='utf-8') as f:
        data = yaml.safe_load(f) or {}
    manuals = []
    for item in data.get('manuals') or []:
        if isinstance(item, dict) and not item.get('app'):
            continue    # sin app: solo se publica en el sitio de documentación (p. ej. gvSIG Mapps)
        try:
            app = str(item.get('app') or '')
            path = safe_relpath(str(item.get('path') or ''))
            if not path:
                raise ValueError('falta path')
            manual = _manual_from(item, app, os.path.join(docs_root, DOCS_DIRNAME), path=path,
                                  repo_root=os.path.dirname(os.path.realpath(docs_root)))
            if manual:
                manuals.append(manual)
        except Exception:
            logger.exception('Manual no válido en %s: %r', os.path.join(docs_root, CENTRAL_MANIFEST_NAME),
                             item.get('slug') if isinstance(item, dict) else item)
    return manuals


def central_root() -> Optional[str]:
    """Carpeta de la documentación central (la que contiene manuales.yml), o None.

    Ajuste DOCS_ROOT: una ruta, u «off» para no usarla. Sin ajuste se busca un checkout o paquete
    de gvsig_doc junto al de gvsigol (<carpeta de gvsigol>/../gvsig_doc/gvSIG): así funciona sin
    configurar en desarrollo y en las imágenes que lo incluyan, y en el resto todo sigue igual."""
    configured = str(getattr(settings, 'DOCS_ROOT', '') or '').strip()
    if configured.lower() in ('off', 'none', 'false', '0'):
        return None
    if configured:
        candidate = configured
    else:
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        candidate = os.path.join(base, 'gvsig_doc', 'gvSIG')
    return candidate if os.path.isfile(os.path.join(candidate, CENTRAL_MANIFEST_NAME)) else None


_cache_lock = threading.Lock()
_manifest_cache = {}  # type: Dict[Tuple[str, str], Tuple[float, list]]


def _cached(manifest: str, parse, kind: str = 'manuals') -> list:
    """Manuales (o tarjetas) de un manifiesto, releídos solo si cambia el fichero."""
    try:
        mtime = os.path.getmtime(manifest)
    except OSError:
        return []
    key = (manifest, kind)
    with _cache_lock:
        cached = _manifest_cache.get(key)
    if not cached or cached[0] != mtime:
        try:
            cached = (mtime, parse())
        except Exception:
            logger.exception('Manifiesto de documentación no válido: %s', manifest)
            cached = (mtime, [])
        with _cache_lock:
            _manifest_cache[key] = cached
    return cached[1]


# Apps de la SPA que no tienen paquete Django (p. ej. @scolab/download): sus manuales centrales llevan
# app: spa_<nombre> en manuales.yml y aparecen solo si alguna app instalada (normalmente la de proyecto)
# declara <nombre> en «spa_apps» de su docs.yml. Sin esa lista, ninguna instalación los muestra.
SPA_APP_PREFIX = 'spa_'


def _parse_spa_apps(root: str) -> List[str]:
    with open(os.path.join(root, MANIFEST_NAME), encoding='utf-8') as f:
        data = yaml.safe_load(f) or {}
    names = []
    for value in data.get('spa_apps') or []:
        name = str(value or '').strip()
        if name.startswith('@scolab/'):
            name = name[len('@scolab/'):]
        if _SLUG_RE.match(name):
            names.append(name)
        else:
            logger.warning('%s: nombre no válido en «spa_apps»: %r', os.path.join(root, MANIFEST_NAME), value)
    return names


def spa_apps() -> set:
    """Apps de la SPA declaradas en «spa_apps» del docs.yml de las apps instaladas."""
    names = set()
    for config in apps.get_app_configs():
        if not config.name.startswith('gvsigol'):
            continue
        root = os.path.join(config.path, DOCS_DIRNAME)
        names.update(_cached(os.path.join(root, MANIFEST_NAME), lambda r=root: _parse_spa_apps(r),
                             kind='spa_apps'))
    return names


def app_enabled(app: str) -> bool:
    """¿Está la app de un manual o pregunta en esta instalación? Un paquete Django, si está instalado;
    spa_<nombre>, si alguna app instalada lo declara en «spa_apps»."""
    if app.startswith(SPA_APP_PREFIX):
        return app[len(SPA_APP_PREFIX):] in spa_apps()
    return apps.is_installed(app)


def all_manuals() -> List[Manual]:
    """Manuales de las apps instaladas: los centrales y los de la carpeta docs/ de cada app. Si un
    manual (app + slug) está en los dos sitios, manda el central."""
    manuals = {}
    for config in apps.get_app_configs():
        if not config.name.startswith('gvsigol'):
            continue
        root = os.path.join(config.path, DOCS_DIRNAME)
        manifest = os.path.join(root, MANIFEST_NAME)
        for manual in _cached(manifest, lambda c=config, r=root: _parse_manifest(c.name, r)):
            manuals[(manual.app, manual.slug)] = manual
    docs_root = central_root()
    if docs_root:
        manifest = os.path.join(docs_root, CENTRAL_MANIFEST_NAME)
        for manual in _cached(manifest, lambda: _parse_central(docs_root)):
            if app_enabled(manual.app):
                manuals[(manual.app, manual.slug)] = manual
    return sorted(manuals.values(), key=lambda m: (m.order, m.app, m.slug))


def find_manual(app: str, slug: str) -> Optional[Manual]:
    return next((m for m in all_manuals() if m.app == app and m.slug == slug), None)


def all_cards() -> List[Card]:
    """Tarjetas PDF («cards» y «overrides») declaradas en el docs.yml de las apps instaladas."""
    cards = []
    for config in apps.get_app_configs():
        if not config.name.startswith('gvsigol'):
            continue
        root = os.path.join(config.path, DOCS_DIRNAME)
        manifest = os.path.join(root, MANIFEST_NAME)
        cards += _cached(manifest, lambda c=config, r=root: _parse_cards(c.name, r), kind='cards')
    return sorted(cards, key=lambda c: (c.order, c.app, c.slug))


def find_card(app: str, slug: str) -> Optional[Card]:
    return next((c for c in all_cards() if c.app == app and c.slug == slug), None)


_reader_available = None


def available() -> bool:
    """¿Están Markdown y nh3? Sin ellos (p. ej. una instalación con Django 2.2 sin esas librerías)
    no se ofrecen los manuales en línea y cada app sigue mostrando su PDF de siempre."""
    global _reader_available
    if _reader_available is None:
        try:
            import markdown  # noqa: F401
            import nh3  # noqa: F401
            _reader_available = True
        except ImportError:
            logger.warning('Centro de documentación: faltan Markdown o nh3; se muestran solo los PDF')
            _reader_available = False
    return _reader_available


def apps_with_manuals() -> set:
    """Apps cuyos manuales en Markdown sustituyen a su PDF (ninguna si el lector no está disponible)."""
    if not available():
        return set()
    return {m.app for m in all_manuals()}


# --------------------------------------------------------------------------------------------
# Permisos e idioma
# --------------------------------------------------------------------------------------------

def can_see(user, audience: str) -> bool:
    if audience == 'public':
        return True
    if not getattr(user, 'is_authenticated', False) or not user.is_active:
        return False
    if audience == 'user':
        return True
    if audience == 'staff':
        return user.is_staff or user.is_superuser
    return user.is_superuser


# Apartados del escritorio. En la web de documentación esos manuales son públicos; dentro del
# producto solo los ve quien puede abrir el apartado.
STAFF_CORE_APPS = frozenset({
    'gvsigol_services',
    'gvsigol_symbology',
    'gvsigol_filemanager',
})
SUPERUSER_CORE_APPS = frozenset({
    'gvsigol_auth',
    'gvsigol_statistics',
})


def _active(user) -> bool:
    return bool(getattr(user, 'is_authenticated', False) and getattr(user, 'is_active', False))


def is_extension_app(app_name: str) -> bool:
    """Plugin o app de proyecto: su manual depende de que esté instalado y de quién lo usa."""
    return bool(app_name) and (app_name.startswith('gvsigol_plugin_') or app_name.startswith('gvsigol_app_'))


def plugin_menu_source(app_name: str) -> Optional[str]:
    """Plantilla del apartado de menú del plugin o de la app de proyecto, si existe."""
    short_name = app_name
    for prefix in ('gvsigol_plugin_', 'gvsigol_app_'):
        if short_name.startswith(prefix):
            short_name = short_name[len(prefix):]
            break
    try:
        app_config = apps.get_app_config(app_name)
    except LookupError:
        return None
    path = os.path.join(app_config.path, 'templates', 'dashboard_%s_menu.html' % short_name)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return handle.read()
    except OSError:
        return None


def menu_source_allows_staff(source: Optional[str]) -> bool:
    """
    Un usuario staff puede usar el apartado si el menú del plugin se le muestra.
    Los apartados exclusivos de administrador no cuentan. Sin menú, tampoco: no hay
    herramienta que ese usuario administre.
    """
    if not source or not source.strip():
        return False
    cleaned = re.sub(r'\{#.*?#\}', '', source, flags=re.DOTALL)
    cleaned = re.sub(r'\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}', '', cleaned, flags=re.DOTALL)
    cleaned = re.sub(r'<!--.*?-->', '', cleaned, flags=re.DOTALL)
    if 'user.is_staff' in cleaned:
        return True
    if 'user.is_superuser' in cleaned:
        return False
    return True


def user_can_see_plugin_manual(user, app_name: str) -> bool:
    """
    Administrador: todos los manuales de plugins instalados.
    Personal: solo los de apartados en los que puede hacer algo.
    Usuario sin ese acceso, también sin sesión: ninguno.
    """
    if not _active(user):
        return False
    if user.is_superuser:
        return True
    if user.is_staff:
        return menu_source_allows_staff(plugin_menu_source(app_name))
    return False


def can_read_admin_manuals(user) -> bool:
    """Guía de administración y manuales de los apartados del escritorio."""
    return _active(user) and (user.is_staff or user.is_superuser)


def app_allows_manual(user, app_name: str, audience: str = 'staff') -> bool:
    """Además de la audiencia del manifiesto: el manual sigue al acceso a la herramienta.
    La misma regla vale en el escritorio, en un plugin, en el visor y en un panel.

    En un plugin o app de proyecto, un manual «public» o «user» lo ve quien indique su audiencia
    (la comprueba can_see); los de «staff» y «superuser» siguen además al menú de la herramienta."""
    if is_extension_app(app_name):
        if audience in ('public', 'user'):
            return True
        return user_can_see_plugin_manual(user, app_name)
    if app_name in SUPERUSER_CORE_APPS:
        return _active(user) and user.is_superuser
    if app_name in STAFF_CORE_APPS:
        return can_read_admin_manuals(user)
    return True


def can_see_manual(user, manual: Manual) -> bool:
    """Audiencia del manifiesto y acceso real a la app. El administrador pasa las dos."""
    if not can_see(user, manual.audience):
        return False
    return app_allows_manual(user, manual.app, manual.audience)


def can_see_card(user, card: Card) -> bool:
    """La misma regla que un manual: audiencia de la tarjeta y acceso a la app que la declara."""
    return can_see(user, card.audience) and app_allows_manual(user, card.app, card.audience)


def visible_cards(user) -> List[Card]:
    return [card for card in all_cards() if can_see_card(user, card)]


def extension_manuals_to_scan(user, installed) -> List[str]:
    """Plugins y apps de proyecto instalados cuyo manual puede ver este usuario."""
    return [
        app_name for app_name in installed
        if is_extension_app(app_name) and user_can_see_plugin_manual(user, app_name)
    ]


def visible_manuals(user, allowed_apps=None) -> List[Manual]:
    """Manuales que el usuario puede ver. El resultado no depende de desde dónde se abre la ayuda.

    allowed_apps se conserva por compatibilidad y, si se indica, limita además las apps de
    plugins; el core no se limita."""
    if not available():
        return []
    result = []
    for manual in all_manuals():
        if not can_see_manual(user, manual):
            continue
        if allowed_apps is not None and not manual.is_core and manual.app not in allowed_apps:
            continue
        if any(can_see(user, p.audience) for p in manual.pages):
            result.append(manual)
    return result


def visible_pages(user, manual: Manual) -> List[Page]:
    return [p for p in manual.pages if can_see(user, p.audience)]


def _normalize_lang(lang) -> str:
    return (lang or '').strip().lower().replace('_', '-')


def main_lang() -> str:
    """Idioma principal del entorno: el primero de LANGUAGES (los demás son adicionales)."""
    return (env_lang_codes() or [SOURCE_LANG])[0]


def docs_release(version: Optional[str] = None) -> str:
    """Release de la documentación que corresponde a una versión de gvSIG Online (por defecto la
    del despliegue, GVSIGOL_VERSION): la rama de gvsig_doc con sus manuales.

    4.4.2 → 4.4; 4.5.0-rc1 → 4.5; 4.5.0-dev (desarrollo) → dev, la rama principal."""
    version = str(version if version is not None else getattr(settings, 'GVSIGOL_VERSION', '') or '').strip()
    if not version or 'dev' in version.lower():
        return 'dev'
    match = re.match(r'^v?(\d+)\.(\d+)', version)
    return '%s.%s' % match.groups() if match else 'dev'


def env_lang_codes() -> List[str]:
    """Códigos de LANGUAGES del entorno, normalizados y en su orden."""
    codes = []
    for item in getattr(settings, 'LANGUAGES', None) or []:
        code = _normalize_lang(item[0] if isinstance(item, (tuple, list)) else item)
        if code and code not in codes:
            codes.append(code)
    return codes


# Idiomas de gvSIG Online (los de _all_gvsigol_supported_languages en settings.py)
KNOWN_LANGS = ('es', 'ca-es-valencia', 'ca', 'en', 'pt', 'de', 'pt-br', 'eu')


def _related(lang) -> List[str]:
    """El idioma y, a continuación, las otras variantes del mismo idioma: pt-br → pt;
    pt → pt-br; ca-es-valencia → ca; ca → ca-es-valencia."""
    code = _normalize_lang(lang)
    if not code:
        return []
    primary = code.split('-')[0]
    variants = [c for c in KNOWN_LANGS + tuple(env_lang_codes()) if c.split('-')[0] == primary]
    return [code, primary] + variants


def lang_codes(lang: str) -> List[str]:
    """Idiomas a probar, en orden: el pedido, otra variante del mismo idioma (pt-br ↔ pt,
    ca-es-valencia ↔ ca), el principal del entorno (y sus variantes) y, como último recurso, el de
    origen de los manuales. Las variantes son traducciones distintas: si se usa otra, la página y la
    tarjeta lo indican (is_fallback)."""
    codes = []
    for code in _related(lang) + _related(main_lang()) + [SOURCE_LANG]:
        if code and code not in codes:
            codes.append(code)
    return codes


def _pick_text(texts: Dict[str, str], lang: str) -> str:
    for code in lang_codes(lang):
        if code in texts:
            return texts[code]
    return next(iter(texts.values()), '')


def text_for(texts: Dict[str, str], lang: str) -> str:
    """El texto en el idioma pedido (o el primero que haya), con el nombre de la marca."""
    return rebrand_text(_pick_text(texts, lang), lang)


def page_file(manual: Manual, page: Page, lang: str) -> Tuple[Optional[str], Optional[str]]:
    """(ruta, idioma) de la página en el idioma pedido o, si no existe, en el de por defecto."""
    for code in lang_codes(lang):
        path = manual.resolve('%s/%s' % (code, page.file))
        if path and os.path.isfile(path):
            return path, code
    return None, None


def is_fallback(used_lang: Optional[str], lang: str) -> bool:
    return bool(used_lang) and used_lang != _normalize_lang(lang or main_lang())


# --------------------------------------------------------------------------------------------
# Fuente de las páginas: el fichero del repositorio (los manuales no se editan desde la web)
# --------------------------------------------------------------------------------------------

def repo_file(manual: Manual, page: Page, lang_code: str) -> Optional[str]:
    path = manual.resolve('%s/%s' % (lang_code, page.file))
    return path if path and os.path.isfile(path) else None


def page_source(manual: Manual, page: Page, lang: str) -> Tuple[Optional[str], Optional[str], float]:
    """(texto Markdown, idioma, versión) de una página, en el primer idioma que la tenga."""
    for code in lang_codes(lang):
        path = repo_file(manual, page, code)
        if path:
            with open(path, encoding='utf-8') as f:
                return f.read(), code, os.path.getmtime(path)
    return None, None, 0.0


_title_cache: Dict[tuple, str] = {}


def page_title(manual: Manual, page: Page, lang: str) -> str:
    """Título de la página: su primer encabezado «# ...» (sin convertir todo el Markdown)."""
    text, used, version = page_source(manual, page, lang)
    if text is None:
        return page.slug
    key = (manual.app, manual.slug, page.slug, used, version)
    title = _title_cache.get(key)
    if title is None:
        title = page.slug
        for line in text.splitlines():
            match = _H1_RE.match(line)
            if match:
                title = match.group(1)
                break
        if len(_title_cache) > 1000:
            _title_cache.clear()
        _title_cache[key] = title
    return rebrand_text(title, used)


# --------------------------------------------------------------------------------------------
# Personalización de una instalación (docs/personalizacion/ de una app de proyecto)
# --------------------------------------------------------------------------------------------

PERSONALIZATION_DIRNAME = 'personalizacion'
BRAND_NAME = 'marca.yml'
CAPTURES_DIRNAME = 'capturas'
FRONT_PAGES_DIRNAME = 'paginas'
_BRAND_KEYS = ('nombre', 'subtitulo', 'logo', 'logo_cabecera', 'colores', 'nombre_en_textos')
_COLOR_KEYS = ('principal', 'oscuro')
_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
_LOGO_TYPES = ('.png', '.jpg', '.jpeg', '.svg')
_IMAGE_TYPES = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg')
# Ancho mínimo de un logo en mapa de bits para que se imprima bien: portada 45 mm y cabecera 32 mm a 300 ppp
LOGO_MIN_WIDTH = 530
HEADER_LOGO_MIN_WIDTH = 380


class Personalization:
    """La carpeta docs/personalizacion/ de la app de proyecto instalada.

    - marca.yml y el logo: solo el PDF (T38). Sin carpeta, o sin logo, el PDF lleva la marca de
      gvSIG Online: la del cliente solo aparece cuando se pone aquí, con calidad de impresión.
      Con «nombre_en_textos: true», además, el nombre sustituye a «gvSIG Online» en los textos del
      lector, de las preguntas frecuentes y del PDF (product_names).
    - paginas/<idioma>/*.md (opcional, T39): páginas tras la portada del PDF (créditos, datos del
      contrato…); las de paginas/<idioma>/<ruta del manual>/ solo en ese manual.
    - capturas/<idioma>/<ruta en docs/ del manual central>: sustituyen a esa imagen en el lector y en
      el PDF; las del idioma principal del entorno y las de capturas/es/ valen también para los
      demás idiomas (T22).
    """

    def __init__(self, app: str, folder: str):
        self.app = app
        self.folder = folder
        self._brand = None          # marca.yml leído (una vez por objeto: uno por petición)

    def __repr__(self):
        return 'Personalization(%r)' % self.app

    def file(self, rel: str) -> Optional[str]:
        """Ruta de un fichero de la carpeta (sin salir de ella), o None si no existe."""
        rel = safe_relpath(rel or '')
        if not rel:
            return None
        root = os.path.realpath(self.folder)
        full = os.path.realpath(os.path.join(root, rel))
        return full if full.startswith(root + os.sep) and os.path.isfile(full) else None

    def front_pages(self, manual_path: str, lang: str) -> Tuple[str, List[Tuple[str, str]]]:
        """Páginas preliminares del PDF de un manual: (idioma, [(nombre, ruta del .md)]) en orden de
        nombre. Las de paginas/<idioma>/ valen para todos los manuales; las de
        paginas/<idioma>/<ruta del manual>/ solo para ese, y sustituyen a la común del mismo nombre.
        Idioma: el pedido, si no el principal del entorno y si no «es» (todas del mismo idioma)."""
        root = os.path.join(self.folder, FRONT_PAGES_DIRNAME)
        if not os.path.isdir(root):
            return '', []
        for code in dict.fromkeys(c for c in (_normalize_lang(lang), main_lang(), SOURCE_LANG) if c):
            found = {}
            for rel in (code, posixpath.join(code, manual_path or '')):
                rel = safe_relpath(rel)
                folder = self.file_dir(posixpath.join(FRONT_PAGES_DIRNAME, rel)) if rel else None
                if folder:
                    for name in os.listdir(folder):
                        if name.endswith('.md') and os.path.isfile(os.path.join(folder, name)):
                            found[name] = os.path.join(folder, name)
            if found:
                return code, sorted(found.items())
        return '', []

    def file_dir(self, rel: str) -> Optional[str]:
        """Ruta de una subcarpeta (sin salir de la carpeta de personalización), o None."""
        rel = safe_relpath(rel or '')
        if not rel:
            return None
        root = os.path.realpath(self.folder)
        full = os.path.realpath(os.path.join(root, rel))
        return full if full.startswith(root + os.sep) and os.path.isdir(full) else None

    def capture(self, docs_rel: str) -> Optional[str]:
        """Captura del cliente para una imagen de docs/ de la documentación central («es/<path>/img/x.png»)."""
        if os.path.splitext(docs_rel)[1].lower() not in _IMAGE_TYPES:
            return None
        return self.file(posixpath.join(CAPTURES_DIRNAME, docs_rel))

    def brand(self) -> dict:
        """marca.yml validado: {'nombre': {idioma: texto}, 'subtitulo': {...}, 'logo': ruta,
        'colores': {'principal', 'oscuro'}}. Lo que no es válido se omite con un aviso en el log."""
        if self._brand is None:
            self._brand = self._read_brand()
        return self._brand

    def _read_brand(self) -> dict:
        path = os.path.join(self.folder, BRAND_NAME)
        if not os.path.isfile(path):
            return {}
        try:
            with open(path, encoding='utf-8') as f:
                data = yaml.safe_load(f) or {}
            if not isinstance(data, dict):
                raise ValueError('no es un diccionario')
        except Exception as e:
            logger.warning('%s: no se puede leer (%s); el PDF sale sin la marca del cliente', path, e)
            return {}
        for key in data:
            if key not in _BRAND_KEYS:
                logger.warning('%s: clave desconocida «%s» (válidas: %s)', path, key, ', '.join(_BRAND_KEYS))
        brand = {}
        for key in ('nombre', 'subtitulo'):
            texts = _texts(data.get(key))
            if texts:
                brand[key] = texts
        # nombre_en_textos: true → el nombre sustituye a «gvSIG Online» en el lector y el PDF
        if data.get('nombre_en_textos') is True and brand.get('nombre'):
            brand['nombre_en_textos'] = True
        elif data.get('nombre_en_textos') not in (None, False):
            logger.warning('%s: «nombre_en_textos» necesita «nombre» y el valor true', path)
        for key, min_width in (('logo', LOGO_MIN_WIDTH), ('logo_cabecera', HEADER_LOGO_MIN_WIDTH)):
            if not data.get(key):
                continue
            logo = self.file(str(data[key]))
            if not logo or os.path.splitext(logo)[1].lower() not in _LOGO_TYPES:
                logger.warning('%s: %s «%s» no encontrado o de un tipo no admitido (%s)',
                               path, key, data[key], ', '.join(_LOGO_TYPES))
            else:
                brand[key] = logo
                _check_logo_quality(logo, min_width)
        colors = data.get('colores') or {}
        if not isinstance(colors, dict):
            logger.warning('%s: «colores» debe tener principal y oscuro', path)
            colors = {}
        valid = {}
        for key, value in colors.items():
            if key not in _COLOR_KEYS or not _COLOR_RE.match(str(value)):
                logger.warning('%s: color «%s: %s» no válido (principal y oscuro, como #1d6b3a)', path, key, value)
            else:
                valid[key] = str(value)
        if 'principal' in valid:
            valid.setdefault('oscuro', _darker(valid['principal']))
            brand['colores'] = valid
        elif valid:
            logger.warning('%s: falta colores.principal; se ignora «oscuro»', path)
        return brand

    def version(self) -> tuple:
        """Fecha de marca.yml, de los logos y de todo paginas/, para la huella del PDF (las capturas
        ya entran por su imagen)."""
        files = [os.path.join(self.folder, BRAND_NAME)]
        files += [self.brand()[key] for key in ('logo', 'logo_cabecera') if self.brand().get(key)]
        for folder, _dirs, names in os.walk(os.path.join(self.folder, FRONT_PAGES_DIRNAME)):
            files += [os.path.join(folder, name) for name in names]
        return tuple(sorted((os.path.relpath(f, self.folder), os.path.getmtime(f))
                            for f in files if os.path.isfile(f)))


def _darker(color: str, factor: float = 0.75) -> str:
    """El color oscurecido (para títulos y degradados cuando marca.yml no trae «oscuro»)."""
    channels = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    return '#' + ''.join('%02x' % int(c * factor) for c in channels)


def _check_logo_quality(path: str, min_width: int = LOGO_MIN_WIDTH):
    if path.lower().endswith('.svg'):
        return
    try:
        from PIL import Image
        with Image.open(path) as im:
            width = im.width
    except Exception:
        logger.warning('%s: no se puede leer el logo', path)
        return
    if width < min_width:
        logger.warning('%s: el logo mide %d px de ancho; para imprimirlo bien hacen falta %d o más (o un SVG)',
                       path, width, min_width)


def personalization() -> Optional[Personalization]:
    """Carpeta de personalización de la instalación: la de la primera app (en el orden de
    INSTALLED_APPS, es decir, de GVSIGOL_PLUGINS) que la tenga, o None."""
    found = []
    for config in apps.get_app_configs():
        if not config.name.startswith('gvsigol_app_'):
            continue
        folder = os.path.join(config.path, DOCS_DIRNAME, PERSONALIZATION_DIRNAME)
        if os.path.isdir(folder):
            found.append(Personalization(config.name, folder))
    if len(found) > 1:
        logger.warning('Varias apps con docs/%s (%s): se usa la de %s', PERSONALIZATION_DIRNAME,
                       ', '.join(p.app for p in found), found[0].app)
    return found[0] if found else None


# --------------------------------------------------------------------------------------------
# Nombre del producto en los textos (marca.yml: «nombre» + «nombre_en_textos: true»)
#
# Con las dos claves, el lector, las preguntas frecuentes y el PDF dicen el nombre de la marca donde
# los manuales dicen «gvSIG Online» (p. ej. LIBRA). Solo en el texto: el código, los bloques <pre>,
# los enlaces y las rutas de imagen no se tocan. Sin la clave, los manuales salen como están.
# --------------------------------------------------------------------------------------------

_PRODUCT_RE = re.compile(r'\bgvSIG\s*[Oo]nline\b')   # también con salto de línea entre las dos palabras
_PRODUCT_SKIP_TAGS = ('code', 'pre', 'kbd', 'samp', 'script', 'style')
_HTML_PART_RE = re.compile(r'(<[^>]*>)')
_HTML_TAG_NAME_RE = re.compile(r'^</?\s*([a-zA-Z0-9]+)')
_HTML_TEXT_ATTR_RE = re.compile(r'(\s(?:alt|title|aria-label)=")([^"]*)(")')
_product_lock = threading.Lock()
_product_state = {'folder': False, 'key': None, 'names': {}}


def product_names() -> Dict[str, str]:
    """{idioma: nombre} que sustituye a «gvSIG Online» en los textos, o {} si no hay que cambiar nada.
    La carpeta de personalización se busca una vez; marca.yml se relee cuando cambia su fecha."""
    with _product_lock:
        if _product_state['folder'] is False:
            custom = personalization()
            _product_state['folder'] = custom.folder if custom else None
        folder = _product_state['folder']
    if not folder:
        return {}
    path = os.path.join(folder, BRAND_NAME)
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return {}
    with _product_lock:
        if _product_state['key'] != key:
            brand = Personalization('', folder).brand()
            names = brand.get('nombre') if brand.get('nombre_en_textos') else None
            _product_state['names'] = dict(names or {})
            _product_state['key'] = key
        return _product_state['names']


def _product_name(lang: str) -> str:
    names = product_names()
    return _pick_text(names, lang) if names else ''


def rebrand_text(text: str, lang: str) -> str:
    """Texto plano (títulos, descripciones, preguntas) con el nombre de la marca."""
    if not text or 'gvSIG' not in text:
        return text
    name = _product_name(lang)
    return _PRODUCT_RE.sub(name, text) if name else text


def rebrand_html(markup: str, lang: str) -> str:
    """HTML ya saneado con el nombre de la marca en el texto y en alt/title/aria-label, nunca dentro
    de <code>, <pre>, <kbd>… ni en href o src."""
    if not markup or 'gvSIG' not in markup:
        return markup
    name = _product_name(lang)
    if not name:
        return markup
    import html as html_lib
    name = html_lib.escape(name)
    parts = _HTML_PART_RE.split(markup)
    skip = 0
    for i, part in enumerate(parts):
        if not part:
            continue
        if part.startswith('<'):
            match = _HTML_TAG_NAME_RE.match(part)
            tag = match.group(1).lower() if match else ''
            if tag in _PRODUCT_SKIP_TAGS and not part.endswith('/>'):
                skip = max(0, skip - 1) if part.startswith('</') else skip + 1
            elif not skip and not part.startswith('</'):
                parts[i] = _HTML_TEXT_ATTR_RE.sub(
                    lambda m: m.group(1) + _PRODUCT_RE.sub(name, m.group(2)) + m.group(3), part)
        elif not skip:
            parts[i] = _PRODUCT_RE.sub(name, part)
    return ''.join(parts)


def _rebrand_toc(tokens: list, lang: str) -> list:
    for token in tokens:
        token['name'] = rebrand_text(token.get('name', ''), lang)
        _rebrand_toc(token.get('children') or [], lang)
    return tokens


def locate_file(app: str, rel: Optional[str]) -> Optional[str]:
    """Ruta de un fichero de docs/ de una app, o None. Lo que no existe en el idioma de la página se busca en el
    principal del entorno y después en el de origen. Lo usan el lector (_files) y el PDF.

    Las imágenes de los manuales centrales se buscan antes entre las capturas de la personalización
    de la instalación: las del idioma de la página, las del principal del entorno y las de español
    (T22). Así, las capturas en portugués de una instalación en portugués valen también mientras
    una página aún no está traducida y se muestra en español."""
    manuals = [m for m in all_manuals() if m.app == app]
    if not manuals or not rel:
        return None
    first, _, rest = rel.partition('/')
    custom = personalization() if rest and first != 'assets' else None
    if custom:
        for code in dict.fromkeys((first, main_lang(), SOURCE_LANG)):
            for manual in manuals:
                if manual.is_central:
                    found = custom.capture(posixpath.join(code, manual.path, rest))
                    if found:
                        return found
    candidates = [rel]
    if rest and first != 'assets':
        for code in (main_lang(), SOURCE_LANG):
            if code != first and code + '/' + rest not in candidates:
                candidates.append(code + '/' + rest)
    for candidate in candidates:
        for manual in manuals:
            full = manual.resolve(candidate)
            if full and os.path.isfile(full):
                return full
    return None


# --------------------------------------------------------------------------------------------
# URLs
# --------------------------------------------------------------------------------------------

def page_url(manual: Manual, page: Page) -> str:
    return reverse('documentation_page', kwargs={'app': manual.app, 'manual': manual.slug, 'page': page.slug})


def public_url(manual: Manual, page: Optional[Page] = None, lang: str = '') -> str:
    """Dirección de un manual (o de una de sus páginas) en la web pública (DOCS_PUBLIC_URL).

    Siempre la de español, que existe en todas las versiones de la web, con ?idioma=<código> si el
    usuario usa otro: la web lleva a la misma página en su idioma (idioma-navegador.js, T35)."""
    base = str(getattr(settings, 'DOCS_PUBLIC_URL', '') or 'https://docs.gvsig-services.com').rstrip('/')
    page = page or (manual.pages[0] if manual.pages else None)
    target = '%s/%s/%s' % (base, manual.path, page.file[:-3] + '.html') if page else '%s/%s/' % (base, manual.path)
    code = _normalize_lang(lang)
    return target + ('?idioma=%s' % code if code and code != SOURCE_LANG else '')


def file_url(app: str, path: str) -> str:
    return reverse('documentation_file', kwargs={'app': app, 'path': path})


def safe_relpath(path: str) -> Optional[str]:
    """Ruta relativa a docs/ normalizada, o None si intenta salir de la carpeta."""
    normalized = posixpath.normpath(path.replace('\\', '/')).lstrip('/')
    if normalized in ('', '.') or normalized.startswith('..') or '/../' in normalized:
        return None
    return normalized


def _locate_page(app: str, current: Manual, page_slug: str,
                 manual_slug: str = '') -> Optional[Tuple[Manual, Page]]:
    """Página por su nombre en una app: primero en el manual indicado (doc:<app>/<manual>/<página>.md,
    para nombres de página que se repiten entre manuales), luego en el actual y luego en los demás."""
    preferred = [m for m in all_manuals() if m.app == app and manual_slug and m.slug == manual_slug]
    candidates = preferred + ([current] if current and current.app == app and current not in preferred else [])
    candidates += [m for m in all_manuals() if m.app == app and m not in candidates]
    for manual in candidates:
        page = manual.page(page_slug)
        if page:
            return manual, page
    return None


# --------------------------------------------------------------------------------------------
# Markdown → HTML
# --------------------------------------------------------------------------------------------

def _link_extension(manual: Manual, lang_dir: str):
    """Extensión de Markdown que resuelve los enlaces (se crea al convertir: import perezoso)."""
    from markdown.extensions import Extension
    from markdown.treeprocessors import Treeprocessor

    class _LinkResolver(Treeprocessor):
        """Convierte los enlaces del Markdown en URLs del centro de documentación."""

        def __init__(self, md, manual: Manual, lang_dir: str):
            super().__init__(md)
            self.manual = manual
            self.lang_dir = lang_dir

        def run(self, root: ElementTree.Element):
            for el in root.iter():
                if el.tag == 'a' and el.get('href'):
                    self._link(el)
                elif el.tag == 'img' and el.get('src'):
                    el.set('src', self._resource(el.get('src')))
                    el.set('loading', 'lazy')

        def _split(self, target: str) -> Tuple[str, str]:
            path, _, fragment = target.partition('#')
            return path, ('#' + fragment if fragment else '')

        def _broken(self, el, target):
            el.set('href', '#')
            el.set('class', ((el.get('class') or '') + ' doc-broken-link').strip())
            el.set('title', target)

        def _link(self, el):
            href = el.get('href')
            if href.startswith('#'):
                return
            if href.startswith('doc:'):
                path, fragment = self._split(href[4:])
                app, _, rel = path.partition('/')
                found = _locate_page(app, self.manual, posixpath.basename(rel)[:-3],
                                     posixpath.dirname(rel)) if rel.endswith('.md') else None
                if found:
                    el.set('href', page_url(*found) + fragment)
                else:
                    self._broken(el, href)
                return
            if _EXTERNAL_RE.match(href):
                el.set('target', '_blank')
                return
            path, fragment = self._split(href)
            if path.endswith('.md'):
                # Sin manual (respuestas de las preguntas frecuentes) solo valen los enlaces doc:
                found = _locate_page(self.manual.app, self.manual, posixpath.basename(path)[:-3]) \
                    if self.manual else None
                if found:
                    el.set('href', page_url(*found) + fragment)
                else:
                    self._broken(el, href)
                return
            el.set('href', self._resource(href))

        def _resource(self, target: str) -> str:
            if target.startswith('#') or _EXTERNAL_RE.match(target) or target.startswith('/'):
                return target
            path, fragment = self._split(target)
            rel = safe_relpath(posixpath.join(self.lang_dir, path)) if self.manual else None
            return file_url(self.manual.app, rel) + fragment if rel else '#'


    from markdown.postprocessors import Postprocessor

    class _RawImageResolver(Postprocessor):
        """Las <img> escritas en HTML (p. ej. dentro de celdas de tabla) no pasan por el árbol:
        se resuelve su src en el HTML final con la misma regla."""

        def __init__(self, md, resolver):
            super().__init__(md)
            self.resolver = resolver

        def run(self, text: str) -> str:
            return _RAW_IMG_SRC_RE.sub(lambda m: m.group(1) + self.resolver._resource(m.group(2)) + m.group(3), text)

    class _LinkExtension(Extension):
        def __init__(self, manual: Manual, lang_dir: str):
            super().__init__()
            self.manual = manual
            self.lang_dir = lang_dir

        def extendMarkdown(self, md):
            resolver = _LinkResolver(md, self.manual, self.lang_dir)
            # Después de los enlaces en línea y antes de serializar
            md.treeprocessors.register(resolver, 'gol_doc_links', 4)
            # Después de reinsertar el HTML en bruto (raw_html, prioridad 30)
            md.postprocessors.register(_RawImageResolver(md, resolver), 'gol_doc_raw_images', 5)

    return _LinkExtension(manual, lang_dir)


_EXTRA_TAGS = {'details', 'summary', 'figure', 'figcaption'}
_ALLOWED_ATTRIBUTES = {
    '*': {'id', 'class', 'title', 'lang'},
    'a': {'href', 'target'},
    'img': {'src', 'alt', 'width', 'height', 'loading'},
    'th': {'align', 'colspan', 'rowspan'},
    'td': {'align', 'colspan', 'rowspan'},
    'ol': {'start'},
    'code': {'class'},
}


def sanitize(html: str) -> str:
    import nh3
    return nh3.clean(html, tags=set(nh3.ALLOWED_TAGS) | _EXTRA_TAGS, attributes=_ALLOWED_ATTRIBUTES,
                     url_schemes={'http', 'https', 'mailto'}, link_rel='noopener noreferrer')


class RenderedPage:
    def __init__(self, html: str, toc: list, title: str, lang: str):
        self.html = html
        self.toc = toc              # [{'id', 'name', 'level', 'children': [...]}] de los h2 y h3
        self.title = title
        self.lang = lang


_render_cache: Dict[tuple, RenderedPage] = {}
_RENDER_CACHE_MAX = 200


def convert(manual: Manual, page: Page, text: str, lang_dir: str) -> RenderedPage:
    """Markdown → HTML limpio con los enlaces resueltos (sin caché: también para la vista previa)."""
    import markdown
    from markdown.extensions.tables import TableExtension
    from markdown.extensions.toc import TocExtension

    md = markdown.Markdown(extensions=[
        'abbr', 'attr_list', 'def_list', 'fenced_code', 'footnotes', 'admonition', 'sane_lists',
        TableExtension(use_align_attribute=True),
        TocExtension(permalink='¶', permalink_title=''),
        _link_extension(manual, lang_dir),
    ], output_format='html')
    html = rebrand_html(sanitize(md.convert(text)), lang_dir)

    tokens = _rebrand_toc(getattr(md, 'toc_tokens', []), lang_dir)
    title = next((t['name'] for t in tokens if t['level'] == 1), page.slug)
    toc = []
    for token in tokens:
        # El h1 es el título de la página: su índice son los h2 (y sus h3)
        toc.extend(token['children'] if token['level'] == 1 else [token])
    return RenderedPage(html=html, toc=toc, title=title, lang=lang_dir)


def render(manual: Manual, page: Page, lang: str) -> Optional[RenderedPage]:
    text, used_lang, version = page_source(manual, page, lang)
    if text is None:
        return None
    key = (manual.app, manual.slug, page.slug, used_lang, version, tuple(sorted(product_names().items())))
    cached = _render_cache.get(key)
    if cached:
        return cached
    rendered = convert(manual, page, text, used_lang)
    if len(_render_cache) >= _RENDER_CACHE_MAX:
        _render_cache.clear()
    _render_cache[key] = rendered
    return rendered


_IMAGE_RE = re.compile(r'!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)')


def referenced_images(text: str, lang_dir: str) -> List[Tuple[str, str]]:
    """Imágenes locales que usa el Markdown: [(ruta relativa a docs/, texto alternativo)]."""
    found, seen = [], set()
    raw = []        # <img> escritas en HTML (dentro de tablas)
    for match in re.finditer(r'<img\b[^>]*>', text or ''):
        src = re.search(r'\bsrc="([^"]+)"', match.group(0))
        alt = re.search(r'\balt="([^"]*)"', match.group(0))
        if src:
            raw.append((alt.group(1) if alt else '', src.group(1)))
    for alt, target in _IMAGE_RE.findall(text or '') + raw:
        target = target.split('#')[0]
        if not target or _EXTERNAL_RE.match(target) or target.startswith('/'):
            continue
        rel = safe_relpath(posixpath.join(lang_dir, target))
        if rel and rel not in seen:
            seen.add(rel)
            found.append((rel, alt))
    return found


# --------------------------------------------------------------------------------------------
# Preguntas frecuentes (T26–T28): gvSIG/faq/<idioma>.yml y docs/personalizacion/faq.yml
# --------------------------------------------------------------------------------------------

FAQ_DIRNAME = 'faq'
FAQ_CUSTOM_NAME = 'faq.yml'
_FAQ_ID_RE = re.compile(r'^[a-z0-9][a-z0-9-]*$')


class FaqItem:
    def __init__(self, faq_id: str, question: Dict[str, str], answer: Dict[str, str], topics: List[str],
                 app: str, audience: str, custom: bool = False):
        self.id = faq_id
        self.question = question        # {idioma: texto}
        self.answer = answer            # {idioma: Markdown}
        self.topics = topics            # ids de tema
        self.app = app
        self.audience = audience
        self.custom = custom            # añadida por la personalización de la instalación

    def __repr__(self):
        return 'FaqItem(%r)' % self.id


class Faq:
    def __init__(self, items: List[FaqItem], topics: Dict[str, Dict[str, str]]):
        self.items = items
        self.topics = topics            # {id de tema: {idioma: etiqueta}}

    def topic_label(self, topic: str, lang: str) -> str:
        return text_for(self.topics.get(topic) or {}, lang) or topic


def _read_yaml(path: str) -> dict:
    try:
        with open(path, encoding='utf-8') as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            raise ValueError('no es un diccionario')
        return data
    except Exception as e:
        logger.warning('%s: no se puede leer (%s)', path, e)
        return {}


def _faq_topics(value, where: str) -> List[str]:
    if not value:
        return []
    if not isinstance(value, list):
        logger.warning('%s: «temas» debe ser una lista', where)
        return []
    return [str(t) for t in value]


def _parse_faq(central_dir: Optional[str], custom_path: Optional[str]) -> Faq:
    items = OrderedDict()   # type: Dict[str, FaqItem]
    topics = {}             # type: Dict[str, Dict[str, str]]
    source = os.path.join(central_dir, SOURCE_LANG + '.yml') if central_dir else None
    if source and os.path.isfile(source):
        data = _read_yaml(source)
        for tid, label in (data.get('temas') or {}).items():
            topics.setdefault(str(tid), {})[SOURCE_LANG] = str(label)
        for entry in data.get('preguntas') or []:
            faq_id = str((entry or {}).get('id') or '') if isinstance(entry, dict) else ''
            where = '%s (%s)' % (source, faq_id or '?')
            if not _FAQ_ID_RE.match(faq_id) or faq_id in items:
                logger.warning('%s: pregunta sin id válido o con el id repetido; se omite', where)
                continue
            if not entry.get('pregunta') or not entry.get('respuesta'):
                logger.warning('%s: falta la pregunta o la respuesta; se omite', where)
                continue
            items[faq_id] = FaqItem(faq_id, {SOURCE_LANG: str(entry['pregunta'])},
                                    {SOURCE_LANG: str(entry['respuesta'])},
                                    _faq_topics(entry.get('temas'), where),
                                    str(entry.get('app') or 'gvsigol_core'),
                                    _audience(entry.get('audiencia'), 'public'))
        # Traducciones: solo textos, por id
        for name in sorted(os.listdir(central_dir)):
            lang = _normalize_lang(name[:-4]) if name.endswith('.yml') else ''
            if not lang or lang == SOURCE_LANG:
                continue
            data = _read_yaml(os.path.join(central_dir, name))
            for tid, label in (data.get('temas') or {}).items():
                topics.setdefault(str(tid), {})[lang] = str(label)
            for entry in data.get('preguntas') or []:
                item = items.get(str(entry.get('id'))) if isinstance(entry, dict) else None
                if item is None:
                    logger.warning('%s: traducción de una pregunta que no está en %s.yml: %r', name, SOURCE_LANG,
                                   entry.get('id') if isinstance(entry, dict) else entry)
                    continue
                if entry.get('pregunta') and entry.get('respuesta'):
                    item.question[lang] = str(entry['pregunta'])
                    item.answer[lang] = str(entry['respuesta'])

    if custom_path:
        data = _read_yaml(custom_path)
        for key in data:
            if key not in ('ocultar', 'temas', 'preguntas'):
                logger.warning('%s: clave desconocida «%s» (válidas: ocultar, temas, preguntas)', custom_path, key)
        for faq_id in data.get('ocultar') or []:
            if items.pop(str(faq_id), None) is None:
                logger.warning('%s: «ocultar» nombra una pregunta que no existe: %s', custom_path, faq_id)
        for tid, labels in (data.get('temas') or {}).items():
            topics.setdefault(str(tid), {}).update(_texts(labels))
        for entry in data.get('preguntas') or []:
            faq_id = str((entry or {}).get('id') or '') if isinstance(entry, dict) else ''
            where = '%s (%s)' % (custom_path, faq_id or '?')
            if not _FAQ_ID_RE.match(faq_id) or faq_id in items:
                logger.warning('%s: pregunta sin id válido o con el id de otra; se omite '
                               '(para cambiar una central, ocúltala y añade la tuya con otro id)', where)
                continue
            question, answer = _texts(entry.get('pregunta')), _texts(entry.get('respuesta'))
            if not question or not answer:
                logger.warning('%s: falta la pregunta o la respuesta; se omite', where)
                continue
            items[faq_id] = FaqItem(faq_id, question, answer, _faq_topics(entry.get('temas'), where),
                                    str(entry.get('app') or 'gvsigol_core'),
                                    _audience(entry.get('audiencia'), 'public'), custom=True)

    for item in items.values():
        unknown = [t for t in item.topics if t not in topics]
        if unknown:
            logger.warning('Pregunta frecuente %s: temas sin etiqueta en la lista «temas»: %s',
                           item.id, ', '.join(unknown))
    return Faq(list(items.values()), topics)


_faq_cache = {}     # type: Dict[str, tuple]


def faq() -> Optional[Faq]:
    """Las preguntas frecuentes de la instalación (centrales con las traducciones, menos las que la
    personalización oculta, más las suyas), o None si no hay ninguna fuente. Se releen al cambiar
    cualquiera de los ficheros."""
    root = central_root()
    central_dir = os.path.join(root, FAQ_DIRNAME) if root else None
    if central_dir and not os.path.isfile(os.path.join(central_dir, SOURCE_LANG + '.yml')):
        central_dir = None
    custom = personalization()
    custom_path = custom.file(FAQ_CUSTOM_NAME) if custom else None
    if not central_dir and not custom_path:
        return None
    files = [os.path.join(central_dir, n) for n in sorted(os.listdir(central_dir)) if n.endswith('.yml')] \
        if central_dir else []
    if custom_path:
        files.append(custom_path)
    key = tuple((f, os.path.getmtime(f)) for f in files)
    with _cache_lock:
        cached = _faq_cache.get('faq')
    if not cached or cached[0] != key:
        try:
            cached = (key, _parse_faq(central_dir, custom_path))
        except Exception:
            logger.exception('Preguntas frecuentes no válidas')
            cached = (key, Faq([], {}))
        with _cache_lock:
            _faq_cache['faq'] = cached
    return cached[1]


def can_see_faq(user, item: FaqItem) -> bool:
    """Como un manual: la app instalada, la audiencia y el acceso del usuario a esa herramienta."""
    return app_enabled(item.app) and can_see(user, item.audience) \
        and app_allows_manual(user, item.app, item.audience)


def visible_faq(user) -> List[FaqItem]:
    if not available():
        return []
    found = faq()
    return [item for item in found.items if can_see_faq(user, item)] if found else []


_faq_render_cache = {}  # type: Dict[tuple, str]


def faq_answer_html(item: FaqItem, lang: str) -> Tuple[str, str]:
    """(HTML de la respuesta, idioma usado). Mismo Markdown y enlaces doc: que los manuales."""
    used = next((code for code in lang_codes(lang) if code in item.answer), next(iter(item.answer)))
    text = item.answer[used]
    key = (item.id, used, text)
    html = _faq_render_cache.get(key)
    if html is None:
        import markdown
        from markdown.extensions.tables import TableExtension
        md = markdown.Markdown(extensions=[
            'abbr', 'attr_list', 'def_list', 'fenced_code', 'admonition', 'sane_lists',
            TableExtension(use_align_attribute=True), _link_extension(None, used),
        ], output_format='html')
        html = sanitize(md.convert(text))
        if len(_faq_render_cache) >= _RENDER_CACHE_MAX:
            _faq_render_cache.clear()
        _faq_render_cache[key] = html
    return rebrand_html(html, used), used
