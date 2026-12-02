# -*- coding: utf-8 -*-
"""
Protección SSRF para las descargas que hace el servidor a URLs que introduce el usuario
(capas externas WMS/WMTS, prueba de conexiones WMS).

Política (decisión 01/12/2026):
- Siempre se bloquean: loopback, enlace local (169.254.x.x, metadatos de nube, fe80::),
  0.0.0.0/8 y sin especificar, multicast y rangos reservados, también como IPv4 mapeada en IPv6.
- Las redes privadas (10/8, 172.16/12, 192.168/16, fc00::/7, 100.64/10) se permiten por defecto
  para no romper los WMS de intranet. EXTERNAL_LAYERS_BLOCK_PRIVATE_NETWORKS=True las bloquea.
- El host de BASE_URL (el propio sitio) siempre se permite.
- Se valida la URL antes de conectar y cada redirección antes de seguirla.

Riesgo residual conocido: entre la comprobación DNS y la conexión de requests el nombre podría
resolver a otra IP (DNS rebinding). No se fija la IP para no saltarse los proxies HTTP de
instalaciones corporativas.
"""
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import requests
from django.conf import settings
from django.utils.translation import gettext as _

MAX_REDIRECTS = 5
_THIS_NETWORK = ipaddress.ip_network('0.0.0.0/8')
_SHARED_NETWORK = ipaddress.ip_network('100.64.0.0/10')


class UnsafeUrlError(ValueError):
    """URL rechazada por la protección SSRF. str(exc) es un mensaje traducido para el usuario."""

    def get_message(self):
        # Las vistas de capas externas muestran e.get_message() en el formulario
        return str(self)


def check_external_layer_post(post, layer_type=None):
    """Valida las URL que el servidor (o GeoServer, con caché) descargará en un alta o edición de
    capa externa WMS/WMTS. `layer_type`: el de la capa existente si el formulario no lo envía."""
    if (post.get('type') or layer_type) not in ('WMS', 'WMTS'):
        return
    for key in ('url', 'get_map_url'):
        value = (post.get(key) or '').strip()
        if value:
            check_url(value)


def _resolve(host, port):
    return sorted({info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})


def _uses_proxy(url, scheme):
    """¿La petición a esta URL saldrá por un proxy? (variables HTTP(S)_PROXY respetando NO_PROXY, o
    settings.PROXIES)."""
    try:
        if requests.utils.get_environ_proxies(url).get(scheme):
            return True
    except Exception:  # noqa: BLE001
        pass
    proxies = getattr(settings, 'PROXIES', None) or {}
    return bool(proxies.get(scheme))


def _block_private():
    return bool(getattr(settings, 'EXTERNAL_LAYERS_BLOCK_PRIVATE_NETWORKS', False))


def _own_host():
    base = getattr(settings, 'BASE_URL', '') or ''
    try:
        return (urlsplit(base).hostname or '').lower()
    except ValueError:
        return ''


def address_allowed(address, block_private=None):
    """¿Se puede conectar a esta IP? (sin tener en cuenta el host propio)."""
    ip = ipaddress.ip_address(str(address).split('%')[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in _THIS_NETWORK:
        return False
    if block_private if block_private is not None else _block_private():
        if ip.is_private or (isinstance(ip, ipaddress.IPv4Address) and ip in _SHARED_NETWORK) or not ip.is_global:
            return False
    return True


def check_url(url, resolver=None, block_private=None):
    """Lanza UnsafeUrlError si la URL no se puede descargar desde el servidor."""
    try:
        parts = urlsplit((url or '').strip())
        port = parts.port
    except ValueError:
        raise UnsafeUrlError(_('The URL is not valid.'))
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise UnsafeUrlError(_('The URL must start with http:// or https:// and include a server name.'))
    if parts.username or parts.password:
        raise UnsafeUrlError(_('The URL cannot include a user name or password.'))
    host = parts.hostname.lower()
    if host == _own_host():
        return
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        addresses = [str(literal)]
    else:
        try:
            addresses = (resolver or _resolve)(host, port or (443 if parts.scheme == 'https' else 80))
        except (socket.gaierror, UnicodeError, OSError):
            if _uses_proxy(url, parts.scheme):
                # Redes corporativas: el servidor no resuelve nombres de Internet y sale por un proxy,
                # que es quien resuelve y conecta. Como antes de esta protección, se permite.
                return
            raise UnsafeUrlError(_('The server of the URL could not be found.'))
    if not addresses or not all(address_allowed(a, block_private) for a in addresses):
        raise UnsafeUrlError(_('The URL points to a local, internal or reserved address, which is not allowed.'))


def safe_get(url, resolver=None, **kwargs):
    """requests.get que valida la URL y cada redirección antes de seguirla."""
    kwargs['allow_redirects'] = False
    current = url
    for _hop in range(MAX_REDIRECTS + 1):
        check_url(current, resolver)
        response = requests.get(current, **kwargs)
        if response.is_redirect or response.status_code in (301, 302, 303, 307, 308):
            location = response.headers.get('Location')
            response.close()
            if not location:
                raise UnsafeUrlError(_('The server answered with a redirection without destination.'))
            current = urljoin(current, location)
            continue
        return response
    raise UnsafeUrlError(_('Too many redirections.'))


def fetch_bytes(url, max_bytes=50 * 1024 * 1024, resolver=None, **kwargs):
    """Cuerpo de la respuesta (como mucho max_bytes). Lanza requests.HTTPError si no es 2xx."""
    kwargs['stream'] = True
    response = safe_get(url, resolver=resolver, **kwargs)
    try:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_content(64 * 1024):
            body.extend(chunk)
            if len(body) > max_bytes:
                raise UnsafeUrlError(_('The response of the server is too large.'))
        return bytes(body)
    finally:
        response.close()


def capabilities_url(service, url, version):
    """URL de GetCapabilities igual que la construye OWSLib. Con versiones antiguas de OWSLib sin
    estos lectores (p. ej. 0.23, la de la pila Django 2.2), se construye a mano con los mismos
    parámetros."""
    try:
        if service == 'WMTS':
            from owslib.wmts import WMTSCapabilitiesReader
            return WMTSCapabilitiesReader(version).capabilities_url(url)
        from owslib.map.common import WMSCapabilitiesReader
        return WMSCapabilitiesReader(version).capabilities_url(url)
    except (ImportError, AttributeError, TypeError):
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
        parts = urlsplit(url)
        query = {k: v for k, v in parse_qsl(parts.query) if k.upper() not in ('SERVICE', 'REQUEST', 'VERSION')}
        query.update({'service': service, 'request': 'GetCapabilities'})
        if version:
            query['version'] = version
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ''))
