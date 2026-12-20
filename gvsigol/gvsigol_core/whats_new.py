"""
Novedades de la versión: la ventana que ven los usuarios al entrar tras una actualización (administración
y visor) y el historial de la página «Novedades».

El contenido está en la documentación central (gvsig_doc), en ``<DOCS_ROOT>/novedades.yml`` (formato
descrito en la cabecera de ese fichero), y llega a cada despliegue en el paquete de docs_fetch junto a los
manuales. Este módulo lo lee, decide qué novedades ve cada usuario (app instalada, perfil, ocultas en el
despliegue) y recuerda cuáles ha visto (WhatsNewSeen, una fila por usuario y novedad).

Reglas:
- la ventana solo muestra la release instalada (la de GVSIGOL_VERSION; en desarrollo, la más reciente del
  fichero). Las anteriores solo salen en el historial;
- «visto» es por novedad: una novedad nueva de un parche sale aunque el resto ya se haya visto;
- quien se da de alta después de que el servidor empiece a servir una release no ve su ventana: sus
  novedades se le marcan como vistas;
- sin sesión no hay novedades;
- WHATS_NEW_ENABLED (auto | true | false): auto = activadas salvo en LIBRA (gvsigol_app_libra);
- se ocultan las novedades de WHATS_NEW_HIDDEN (variable de entorno) y las que un superusuario oculta
  desde la administración (GolSettings).

Compatible con Python 3.6 y Django 2.2 (el core también se usa en LIBRA).
"""
import html
import logging
import os
import re
from typing import Dict, List, Optional

import yaml
from django.apps import apps
from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from gvsigol_core import docs_center as dc

logger = logging.getLogger('gvsigol')

NEWS_NAME = 'novedades.yml'
SIDES = ('viewer', 'admin')
AUDIENCES = ('user', 'staff', 'superuser')
IMAGE_TYPES = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg')
SETTINGS_PLUGIN = 'gvsigol_core'
HIDDEN_KEY = 'whats_new_hidden'
SINCE_KEY = 'whats_new_since_%s'
LIBRA_APP = 'gvsigol_app_libra'

_RELEASE_RE = re.compile(r'^\d+\.\d+$')
_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$')


# --------------------------------------------------------------------------------------------
# Manifiesto
# --------------------------------------------------------------------------------------------

class Item:
    def __init__(self, id: str, release: str, side: str, featured: bool, app: str, audience: str,
                 title: Dict[str, str], text: Dict[str, str], image: str, manual: Optional[dict]):
        self.id = id
        self.release = release
        self.side = side
        self.featured = featured
        self.app = app              # paquete Django o spa_<nombre>; vacío = del core
        self.audience = audience
        self.title = title
        self.text = text
        self.image = image          # relativa a docs/<idioma>/; vacío = sin imagen
        self.manual = manual        # {'app', 'slug', 'page'} o None

    def __repr__(self):
        return 'Item(%r)' % self.id


class Release:
    def __init__(self, release: str, date: str, items: List[Item]):
        self.release = release
        self.date = date
        self.items = items

    def __repr__(self):
        return 'Release(%r, %d)' % (self.release, len(self.items))


def _texts(value) -> Dict[str, str]:
    if isinstance(value, dict):
        return {dc._normalize_lang(k): str(v).strip() for k, v in value.items() if v is not None and str(v).strip()}
    if value is not None and str(value).strip():
        return {dc.SOURCE_LANG: str(value).strip()}
    return {}


def _item_from(data: dict, release: str) -> Item:
    item_id = str(data.get('id') or '')
    if not _ID_RE.match(item_id):
        raise ValueError('id no válido')
    side = str(data.get('side') or '')
    if side not in SIDES:
        raise ValueError('side no válido')
    audience = str(data.get('audience') or 'user')
    if audience not in AUDIENCES:
        raise ValueError('audience no válida')
    title, text = _texts(data.get('title')), _texts(data.get('text'))
    if not title or not text:
        raise ValueError('falta title o text')
    image = ''
    if data.get('image'):
        image = dc.safe_relpath(str(data['image'])) or ''
        if not image or os.path.splitext(image)[1].lower() not in IMAGE_TYPES:
            raise ValueError('image no válida')
    manual = data.get('manual')
    if manual is not None:
        if not isinstance(manual, dict) or not manual.get('app') or not manual.get('slug'):
            raise ValueError('manual no válido')
        manual = {'app': str(manual['app']), 'slug': str(manual['slug']), 'page': str(manual.get('page') or '')}
    return Item(item_id, release, side, bool(data.get('featured')), str(data.get('app') or ''), audience,
                title, text, image, manual)


def _parse(path: str) -> List[Release]:
    """Bloques de novedades.yml. Una novedad o una release con errores se omite (con aviso en el log)
    sin afectar a las demás; un id repetido se queda con la primera aparición."""
    with open(path, encoding='utf-8') as f:
        data = yaml.safe_load(f) or {}
    result, seen = [], set()
    for block in data.get('releases') or []:
        if not isinstance(block, dict) or not _RELEASE_RE.match(str(block.get('release') or '')):
            logger.warning('Novedades: release no válida en %s: %r', path, block)
            continue
        release = str(block['release'])
        items = []
        for raw in block.get('items') or []:
            try:
                if not isinstance(raw, dict):
                    raise ValueError('no es un diccionario')
                item = _item_from(raw, release)
                if item.id in seen:
                    raise ValueError('id repetido')
            except ValueError as exc:
                logger.warning('Novedades: novedad no válida en %s (%s): %r', path, exc,
                               raw.get('id') if isinstance(raw, dict) else raw)
                continue
            seen.add(item.id)
            items.append(item)
        result.append(Release(release, str(block.get('date') or ''), items))
    return result


def news_path() -> Optional[str]:
    root = dc.central_root()
    if not root:
        return None
    path = os.path.join(root, NEWS_NAME)
    return path if os.path.isfile(path) else None


def releases() -> List[Release]:
    """Releases del fichero, en su orden (la más reciente primero). Se releen solo si cambia."""
    path = news_path()
    return dc._cached(path, lambda: _parse(path), kind='whats_new') if path else []


def installed_release() -> Optional[Release]:
    """La release instalada: la de GVSIGOL_VERSION o, en desarrollo (dev), la primera del fichero."""
    blocks = releases()
    if not blocks:
        return None
    current = dc.docs_release()
    if current == 'dev':
        return blocks[0]
    return next((b for b in blocks if b.release == current), None)


def find_item(item_id: str) -> Optional[Item]:
    for block in releases():
        for item in block.items:
            if item.id == item_id:
                return item
    return None


# --------------------------------------------------------------------------------------------
# Activación y novedades ocultas
# --------------------------------------------------------------------------------------------

def enabled() -> bool:
    value = str(getattr(settings, 'WHATS_NEW_ENABLED', 'auto') or 'auto').strip().lower()
    if value in ('false', '0', 'off', 'no'):
        return False
    if value in ('true', '1', 'on', 'yes'):
        return True
    return not apps.is_installed(LIBRA_APP)


def _settings_manager():
    from gvsigol_core.models import GolSettings
    return GolSettings.objects


def env_hidden_ids() -> set:
    value = getattr(settings, 'WHATS_NEW_HIDDEN', None) or []
    if isinstance(value, str):
        value = value.split(',')
    return {str(v).strip() for v in value if str(v).strip()}


def admin_hidden_ids() -> set:
    value = _settings_manager().get_value(SETTINGS_PLUGIN, HIDDEN_KEY, '')
    return {v.strip() for v in str(value or '').split(',') if v.strip()}


def hidden_ids() -> set:
    return env_hidden_ids() | admin_hidden_ids()


def set_hidden(item_id: str, hidden: bool) -> None:
    """Oculta o vuelve a mostrar una novedad en este despliegue (las de WHATS_NEW_HIDDEN no cambian)."""
    ids = admin_hidden_ids()
    if hidden:
        ids.add(item_id)
    else:
        ids.discard(item_id)
    _settings_manager().set_value(SETTINGS_PLUGIN, HIDDEN_KEY, ','.join(sorted(ids)))


def is_visible(user, item: Item, hidden: Optional[set] = None) -> bool:
    """¿Ve este usuario la novedad? Con sesión, con el perfil de su audience, con su app instalada y
    sin ocultar en el despliegue."""
    if not getattr(user, 'is_authenticated', False) or not dc.can_see(user, item.audience):
        return False
    if item.app and not dc.app_enabled(item.app):
        return False
    return item.id not in (hidden_ids() if hidden is None else hidden)


# --------------------------------------------------------------------------------------------
# Vistas por usuario
# --------------------------------------------------------------------------------------------

def _stored_since(release: str):
    """Cuándo se anotó la release en este servidor, sin anotarla (None si aún no)."""
    return parse_datetime(str(_settings_manager().get_value(SETTINGS_PLUGIN, SINCE_KEY % release, '') or ''))


def release_since(release: str):
    """Cuándo empezó este servidor a servir la release (se anota la primera vez que se pide)."""
    manager = _settings_manager()
    key = SINCE_KEY % release
    value = _stored_since(release)
    if value:
        return value
    now = timezone.now()
    try:
        with transaction.atomic():
            manager.set_value(SETTINGS_PLUGIN, key, now.isoformat())
    except IntegrityError:
        # Otra petición la anotó a la vez
        return parse_datetime(str(manager.get_value(SETTINGS_PLUGIN, key, '') or '')) or now
    return now


def seen_ids(user, ids) -> set:
    from gvsigol_core.models import WhatsNewSeen
    return set(WhatsNewSeen.objects.filter(user=user, item_id__in=list(ids)).values_list('item_id', flat=True))


def _store_seen(user, ids) -> None:
    from gvsigol_core.models import WhatsNewSeen
    WhatsNewSeen.objects.bulk_create([WhatsNewSeen(user=user, item_id=i) for i in ids], ignore_conflicts=True)


def _mark_new_user(user, block: Release, items: List[Item]) -> set:
    """Usuario dado de alta después de que el servidor empezara a servir la release: sus novedades
    actuales cuentan como vistas (solo la primera vez: las que lleguen después en un parche, no)."""
    ids = [i.id for i in items]
    if not ids or seen_ids(user, ids):
        return set()
    joined = getattr(user, 'date_joined', None)
    if not joined or joined < release_since(block.release):
        return set()
    _store_seen(user, ids)
    return set(ids)


def mark_seen(user, ids) -> List[str]:
    """Marca como vistas las novedades indicadas que el usuario ve en la release instalada."""
    block = installed_release()
    if not block or not enabled() or not getattr(user, 'is_authenticated', False):
        return []
    hidden = hidden_ids()
    wanted = {str(i) for i in ids or []}
    valid = [i.id for i in block.items if i.id in wanted and is_visible(user, i, hidden)]
    _store_seen(user, valid)
    return valid


# --------------------------------------------------------------------------------------------
# Datos para la ventana y el historial
# --------------------------------------------------------------------------------------------

def render_text(text: str, lang: str) -> str:
    """Markdown sencillo de una novedad, saneado y con el nombre de la marca."""
    text = dc.rebrand_text(text or '', lang)
    if dc.available():
        import markdown
        return dc.rebrand_html(dc.sanitize(markdown.markdown(text)), lang)
    return '<p>%s</p>' % html.escape(text)


def manual_url(user, item: Item) -> Optional[str]:
    """Página del manual, si existe, el lector está disponible y el usuario la puede ver."""
    if not item.manual or not dc.available():
        return None
    manual = dc.find_manual(item.manual['app'], item.manual['slug'])
    if not manual or not dc.can_see_manual(user, manual):
        return None
    pages = dc.visible_pages(user, manual)
    wanted = item.manual.get('page') or ''
    page = next((p for p in pages if p.file == wanted or p.slug == wanted), None) if wanted else \
        (pages[0] if pages else None)
    return dc.page_url(manual, page) if page else None


def image_url(item: Item) -> Optional[str]:
    return reverse('whats_new_file', kwargs={'path': item.image}) if item.image else None


def image_file(path: str, lang: str) -> Optional[str]:
    """Fichero de una imagen citada por alguna novedad (de cualquier release), en el idioma pedido o en
    el de respaldo. Solo se sirven imágenes de novedades, nunca otros ficheros de la documentación.

    No depende del usuario: la SPA las pide con <img>, que no lleva el token, y son las ilustraciones
    de los manuales, que también están en la web pública de la documentación."""
    rel = dc.safe_relpath(path or '')
    root = dc.central_root()
    if not rel or not root or os.path.splitext(rel)[1].lower() not in IMAGE_TYPES:
        return None
    if not any(i.image == rel for b in releases() for i in b.items):
        return None
    docs = os.path.realpath(os.path.join(root, dc.DOCS_DIRNAME))
    for code in dc.lang_codes(lang):
        full = os.path.realpath(os.path.join(docs, code, rel))
        if full.startswith(docs + os.sep) and os.path.isfile(full):
            return full
    return None


def serialize(user, item: Item, lang: str, seen: bool) -> dict:
    return {
        'id': item.id,
        'side': item.side,
        'featured': item.featured,
        'title': dc.text_for(item.title, lang),
        'html': render_text(dc._pick_text(item.text, lang), lang),
        'image_url': image_url(item),
        'manual_url': manual_url(user, item),
        'seen': seen,
    }


def payload(user, lang: str, side: Optional[str] = None) -> dict:
    """Novedades de la release instalada para un usuario (y un lado, si se indica).

    show: hay alguna destacada sin ver, así que la ventana se debe abrir."""
    result = {'enabled': False, 'release': None, 'version': getattr(settings, 'GVSIGOL_VERSION', ''),
              'show': False, 'items': [], 'history_url': None}
    block = installed_release()
    if not enabled() or not block or not getattr(user, 'is_authenticated', False):
        return result
    hidden = hidden_ids()
    items = [i for i in block.items if is_visible(user, i, hidden)]
    auto = _mark_new_user(user, block, items)
    seen = seen_ids(user, [i.id for i in items]) | auto
    if side in SIDES:
        items = [i for i in items if i.side == side]
    result.update({
        'enabled': True,
        'release': block.release,
        'show': any(i.featured and i.id not in seen for i in items),
        'items': [serialize(user, i, lang, i.id in seen) for i in items],
        'history_url': history_url(),
    })
    return result


def history_url() -> Optional[str]:
    """Página «Novedades» (fase 4); None mientras no exista."""
    try:
        return reverse('whats_new_history')
    except Exception:
        return None


def history(user, lang: str) -> List[dict]:
    """Página «Novedades»: la release instalada y las anteriores (nunca las posteriores, por si el
    fichero va por delante de la instalación), con las novedades que ve el usuario.

    Cada release: {release, date, current, since, featured: [...], others: [...]}; since es cuándo
    se instaló en este servidor (solo la instalada, si ya se ha anotado)."""
    if not enabled() or not getattr(user, 'is_authenticated', False):
        return []
    blocks = releases()
    installed = installed_release()
    if installed is not None:
        blocks = blocks[blocks.index(installed):]
    hidden = hidden_ids()
    result = []
    for block in blocks:
        items = [serialize(user, i, lang, True) for i in block.items if is_visible(user, i, hidden)]
        if not items:
            continue
        current = block is installed
        result.append({
            'release': block.release,
            'date': block.date,
            'current': current,
            'since': _stored_since(block.release) if current else None,
            'featured': [i for i in items if i['featured']],
            'others': [i for i in items if not i['featured']],
            'items': items,
        })
    return result


def admin_listing(lang: str) -> dict:
    """Para el superusuario: las novedades de la release instalada, con si su app está instalada y si
    están ocultas (y por qué: desde la administración o por WHATS_NEW_HIDDEN)."""
    block = installed_release()
    env_hidden, admin_hidden = env_hidden_ids(), admin_hidden_ids()
    items = []
    for item in (block.items if block else []):
        items.append({
            'id': item.id,
            'side': item.side,
            'featured': item.featured,
            'audience': item.audience,
            'title': dc.text_for(item.title, lang),
            'installed': not item.app or dc.app_enabled(item.app),
            'hidden': item.id in env_hidden or item.id in admin_hidden,
            'hidden_by_env': item.id in env_hidden,
        })
    return {'enabled': enabled(), 'release': block.release if block else None, 'items': items}
