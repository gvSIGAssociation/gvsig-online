# -*- coding: utf-8 -*-
"""
Protección común de los endpoints públicos (sin sesión) de gvSIG Online.

- Límite de peticiones por IP real del cliente, con una o varias ventanas de
  tiempo: '30/min,300/hour' (unidades: s, min, hour, day). Contadores por
  ventana fija en la caché compartida 'public_api' (todos los procesos).
- PublicApiThrottle: límite general (PUBLIC_API_RATE), configurado como límite
  por defecto de DRF, así que lo tiene cualquier endpoint de la API que no
  declare uno propio. Los que generan datos o calculan declaran uno más estricto.
- public_api_throttle: el mismo límite para vistas Django normales (sin DRF).
- Redes exentas (lista blanca): PUBLIC_API_EXEMPT_NETWORKS, p. ej. la red
  interna de un equipo de trabajo ('10.0.0.0/8,192.168.1.0/24'). Sin límites
  de peticiones ni cuotas.
- client_key(): identificador del cliente para cuotas de espacio de lo que
  genera en el servidor (un hash, no la IP en claro).

Con sesión no se aplica ningún límite.

Detrás de Apache o nginx todas las peticiones llegan a Django con la IP del
proxy: sin leer X-Forwarded-For, el límite sería uno solo para todos los
anónimos. PUBLIC_API_NUM_PROXIES indica cuántos proxies hay delante.
"""
import hashlib
import ipaddress
import logging
import math
import time
from functools import lru_cache, wraps

from django.conf import settings
from django.core.cache import caches
from django.core.cache.backends.base import InvalidCacheBackendError
from django.http import JsonResponse
from django.utils.translation import gettext as _
from rest_framework.throttling import BaseThrottle

from . import defaults

logger = logging.getLogger('gvsigol')

_UNITS = {
    's': 1, 'sec': 1, 'second': 1,
    'm': 60, 'min': 60, 'minute': 60,
    'h': 3600, 'hour': 3600,
    'd': 86400, 'day': 86400,
}


def setting(name):
    return getattr(settings, name, getattr(defaults, name, None))


def _num_proxies():
    value = setting('PUBLIC_API_NUM_PROXIES')
    if value in (None, ''):
        # Nombre anterior, de cuando solo lo usaba la conversión de formatos
        value = getattr(settings, 'FORMATCONVERTER_NUM_PROXIES', None)
        if value in (None, ''):
            import os
            value = os.environ.get('FORMATCONVERTER_NUM_PROXIES', 1)
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


def _cache():
    # Compartida entre procesos (DatabaseCache 'public_api'); si un despliegue
    # no la tiene configurada, la caché por defecto
    try:
        return caches['public_api']
    except InvalidCacheBackendError:
        return caches['default']


def client_ident(request):
    remote = request.META.get('REMOTE_ADDR') or ''
    num_proxies = _num_proxies()
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR') or ''
    if num_proxies and forwarded:
        addrs = [addr.strip() for addr in forwarded.split(',') if addr.strip()]
        if addrs:
            # La última entrada la añade nuestro proxy: es la única fiable
            return addrs[-min(num_proxies, len(addrs))]
    return remote


@lru_cache(maxsize=8)
def _parse_networks(raw):
    networks = []
    for item in raw:
        item = item.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            logger.warning('PUBLIC_API_EXEMPT_NETWORKS: red no válida %r', item)
    return tuple(networks)


def exempt_networks():
    raw = setting('PUBLIC_API_EXEMPT_NETWORKS') or ''
    if isinstance(raw, str):
        raw = raw.replace(';', ',').split(',')
    return _parse_networks(tuple(str(item) for item in raw))


def is_exempt_ip(ip):
    try:
        address = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return False
    return any(address in network for network in exempt_networks())


def is_exempt(request):
    return is_exempt_ip(client_ident(request))


def _is_authenticated(request):
    user = getattr(request, 'user', None)
    return bool(user is not None and user.is_authenticated)


def client_key(request):
    """
    Identificador del cliente anónimo para cuotas de espacio, o None si no se
    le aplica (usuario con sesión o red exenta). Es un hash: la IP no se guarda.
    """
    if _is_authenticated(request):
        return None
    ip = client_ident(request)
    if is_exempt_ip(ip):
        return None
    secret = getattr(settings, 'SECRET_KEY', '') or ''
    return hashlib.sha256('{0}|{1}'.format(secret, ip).encode('utf-8')).hexdigest()[:32]


def parse_rates(text):
    """'30/min,300/hour' -> [(30, 60), (300, 3600)]."""
    rates = []
    for part in str(text or '').replace(';', ',').split(','):
        part = part.strip()
        if not part:
            continue
        try:
            num, period = part.split('/', 1)
            period = period.strip().lower()
            digits = ''.join(ch for ch in period if ch.isdigit())
            unit = period[len(digits):] or 's'
            duration = _UNITS[unit] * (int(digits) if digits else 1)
            rates.append((int(num), duration))
        except (ValueError, KeyError):
            logger.warning('Límite de peticiones no válido: %r', part)
    return rates


def check_rate(scope, rate, ident):
    """
    Cuenta una petición de ident en scope. Devuelve None si se permite, o los
    segundos que tiene que esperar. Contadores por ventana fija: baratos de
    guardar (un número por ventana) aunque el límite sea de miles por hora.
    """
    rates = parse_rates(rate)
    if not rates:
        return None
    now = time.time()
    store = _cache()
    keys = []
    wait = None
    for num, duration in rates:
        bucket = int(now // duration)
        key = 'pubapi:{0}:{1}:{2}:{3}'.format(scope, duration, bucket, ident)
        if (store.get(key) or 0) >= num:
            remaining = (bucket + 1) * duration - now
            wait = max(wait or 0, remaining)
        keys.append((key, duration))
    if wait is not None:
        return wait
    for key, duration in keys:
        try:
            store.incr(key)
        except ValueError:
            store.set(key, 1, duration + 5)
    return None


class ClientAnonRateThrottle(BaseThrottle):
    """
    Límite de peticiones (DRF) para clientes sin sesión, por IP real, con una o
    varias ventanas de tiempo. No se aplica con sesión ni a redes exentas.
    Las subclases definen scope y get_rate().
    """
    scope = 'anon'
    rate = None

    def get_rate(self):
        return self.rate

    def get_ident(self, request):
        return client_ident(request)

    def allow_request(self, request, view):
        self._wait = None
        if _is_authenticated(request):
            return True
        ident = self.get_ident(request)
        if is_exempt_ip(ident):
            return True
        self._wait = check_rate(self.scope, self.get_rate(), ident)
        return self._wait is None

    def wait(self):
        return self._wait


class PublicApiThrottle(ClientAnonRateThrottle):
    """Límite general de la API sin sesión (por defecto en DRF)."""
    scope = 'public_api'

    def get_rate(self):
        return setting('PUBLIC_API_RATE')


def public_api_throttle(scope='public_api', rate_setting='PUBLIC_API_RATE'):
    """
    El mismo límite para vistas Django normales (sin DRF). Sin sesión y fuera
    de las redes exentas, al superarlo responde 429 con Retry-After.
    """
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not _is_authenticated(request):
                ident = client_ident(request)
                if not is_exempt_ip(ident):
                    wait = check_rate(scope, setting(rate_setting), ident)
                    if wait is not None:
                        response = JsonResponse(
                            {'status': 'error', 'error': 'throttled',
                             'message': _('Too many requests. Wait a moment and try again')},
                            status=429)
                        response['Retry-After'] = str(int(math.ceil(wait)))
                        return response
            return view(request, *args, **kwargs)
        return wrapper
    return decorator
