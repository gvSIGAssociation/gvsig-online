# -*- coding: utf-8 -*-
"""Protección SSRF de las capas externas (gvsigol_services.url_safety). Sin red: resolutor falso."""
from unittest import mock

from django.test import RequestFactory, SimpleTestCase, override_settings

from gvsigol_services import url_safety
from gvsigol_services.url_safety import UnsafeUrlError, check_url


def resolver(mapping):
    def resolve(host, port):
        return mapping[host]
    return resolve


HOSTS = resolver({
    'www.ign.es': ['193.146.183.152'],
    'intranet.gva.es': ['10.20.30.40'],
    'mixto.example.com': ['8.8.8.8', '127.0.0.1'],
    'meta.example.com': ['169.254.169.254'],
    'v6local.example.com': ['::1'],
    'mapeada.example.com': ['::ffff:127.0.0.1'],
    'cgnat.example.com': ['100.64.0.1'],
    'ula.example.com': ['fd00::1'],
})


@override_settings(BASE_URL='https://gvsig.example.org', EXTERNAL_LAYERS_BLOCK_PRIVATE_NETWORKS=False)
class CheckUrlTest(SimpleTestCase):

    def test_public_and_private_allowed_by_default(self):
        for url in ('https://www.ign.es/wms', 'http://intranet.gva.es/wms', 'http://10.1.2.3:8080/geoserver/wms',
                    'http://192.168.1.5/wms', 'http://cgnat.example.com/', 'http://ula.example.com/'):
            check_url(url, HOSTS)

    def test_always_blocked(self):
        for url in ('http://127.0.0.1/', 'http://127.5.5.5/', 'http://[::1]/', 'http://169.254.169.254/latest/',
                    'http://0.0.0.0/', 'http://0.1.2.3/', 'http://224.0.0.1/', 'http://240.0.0.1/',
                    'http://[fe80::1]/', 'http://[::ffff:127.0.0.1]/', 'http://mixto.example.com/',
                    'http://meta.example.com/', 'http://v6local.example.com/', 'http://mapeada.example.com/'):
            with self.assertRaises(UnsafeUrlError, msg=url):
                check_url(url, HOSTS)

    def test_bad_urls(self):
        for url in ('file:///etc/passwd', 'ftp://www.ign.es/', 'gopher://x', 'www.ign.es/wms', '',
                    'http://usuario:clave@www.ign.es/', 'http://www.ign.es:99999/'):
            with self.assertRaises(UnsafeUrlError, msg=url):
                check_url(url, HOSTS)

    def test_own_host_always_allowed(self):
        with override_settings(BASE_URL='https://localhost'):
            check_url('https://localhost/geoserver/wms', resolver({'localhost': ['127.0.0.1']}))

    def test_capabilities_url_same_as_owslib_and_fallback(self):
        from owslib.map.common import WMSCapabilitiesReader
        from owslib.wmts import WMTSCapabilitiesReader
        base = 'https://www.ign.es/wms-inspire/pnoa-ma?map=x'
        self.assertEqual(url_safety.capabilities_url('WMS', base, '1.3.0'),
                         WMSCapabilitiesReader('1.3.0').capabilities_url(base))
        self.assertEqual(url_safety.capabilities_url('WMTS', base, '1.0.0'),
                         WMTSCapabilitiesReader('1.0.0').capabilities_url(base))
        import builtins
        real_import = builtins.__import__

        def no_readers(name, *args, **kwargs):
            if name in ('owslib.map.common', 'owslib.wmts'):
                raise ImportError(name)
            return real_import(name, *args, **kwargs)
        with mock.patch('builtins.__import__', no_readers):
            manual = url_safety.capabilities_url('WMS', base, '1.1.1')
        self.assertIn('service=WMS', manual)
        self.assertIn('request=GetCapabilities', manual)
        self.assertIn('version=1.1.1', manual)
        self.assertIn('map=x', manual)

    def test_unresolvable_behind_proxy_allowed(self):
        def fail(host, port):
            import socket
            raise socket.gaierror('sin DNS')
        with self.assertRaises(UnsafeUrlError):
            check_url('https://servicio.example.org/wms', fail)
        with mock.patch.dict('os.environ', {'HTTPS_PROXY': 'http://proxy.corp:8080', 'NO_PROXY': ''}):
            check_url('https://servicio.example.org/wms', fail)
            # NO_PROXY: no sale por el proxy, así que vuelve a rechazarse
            with mock.patch.dict('os.environ', {'NO_PROXY': 'example.org'}):
                with self.assertRaises(UnsafeUrlError):
                    check_url('https://servicio.example.org/wms', fail)
        with override_settings(PROXIES={'http': None, 'https': 'http://proxy.corp:8080'}):
            check_url('https://servicio.example.org/wms', fail)

    def test_proxy_never_allows_internal_addresses(self):
        with mock.patch.dict('os.environ', {'HTTPS_PROXY': 'http://proxy.corp:8080'}):
            for url in ('https://127.0.0.1/', 'https://169.254.169.254/latest/meta-data/'):
                with self.assertRaises(UnsafeUrlError, msg=url):
                    check_url(url)

    @override_settings(EXTERNAL_LAYERS_BLOCK_PRIVATE_NETWORKS=True)
    def test_block_private_networks_setting(self):
        check_url('https://www.ign.es/wms', HOSTS)
        for url in ('http://intranet.gva.es/wms', 'http://10.1.2.3/', 'http://192.168.1.5/', 'http://172.16.0.1/',
                    'http://cgnat.example.com/', 'http://ula.example.com/'):
            with self.assertRaises(UnsafeUrlError, msg=url):
                check_url(url, HOSTS)

    def test_message_for_forms(self):
        try:
            check_url('http://127.0.0.1/', HOSTS)
        except UnsafeUrlError as e:
            self.assertTrue(e.get_message())
            self.assertEqual(e.get_message(), str(e))

    def test_external_layer_post(self):
        url_safety.check_external_layer_post({'type': 'XYZ', 'url': 'http://127.0.0.1/{z}/{x}/{y}.png'})
        with mock.patch.object(url_safety, '_resolve', HOSTS):
            url_safety.check_external_layer_post({'type': 'WMS', 'url': 'https://www.ign.es/wms',
                                                  'get_map_url': 'https://www.ign.es/wms?'})
            for post in ({'type': 'WMS', 'url': 'http://169.254.169.254/'},
                         {'type': 'WMS', 'url': 'https://www.ign.es/wms', 'get_map_url': 'http://127.0.0.1/wms'},
                         {'url': 'http://127.0.0.1/'}):
                with self.assertRaises(UnsafeUrlError):
                    url_safety.check_external_layer_post(post, layer_type='WMTS')


class FakeResponse:
    def __init__(self, status, location=None, body=b''):
        self.status_code = status
        self.headers = {'Location': location} if location else {}
        self.is_redirect = status in (301, 302, 303, 307, 308) and bool(location)
        self.body = body
        self.content = body

    def close(self):
        pass

    def raise_for_status(self):
        if self.status_code >= 400:
            raise Exception('HTTP %s' % self.status_code)

    def iter_content(self, size):
        return iter([self.body])


@override_settings(BASE_URL='https://gvsig.example.org', EXTERNAL_LAYERS_BLOCK_PRIVATE_NETWORKS=False)
class SafeGetTest(SimpleTestCase):

    def test_redirect_to_internal_blocked_before_connecting(self):
        calls = []

        def fake_get(url, **kw):
            calls.append((url, kw.get('allow_redirects')))
            return FakeResponse(302, location='http://169.254.169.254/latest/meta-data/')
        with mock.patch.object(url_safety.requests, 'get', fake_get):
            with self.assertRaises(UnsafeUrlError):
                url_safety.safe_get('https://www.ign.es/wms', resolver=HOSTS)
        self.assertEqual(calls, [('https://www.ign.es/wms', False)])

    def test_redirect_to_public_followed(self):
        responses = [FakeResponse(301, location='/wms2'), FakeResponse(200, body=b'<ok/>')]
        with mock.patch.object(url_safety.requests, 'get', lambda url, **kw: responses.pop(0)):
            self.assertEqual(url_safety.fetch_bytes('https://www.ign.es/wms', resolver=HOSTS), b'<ok/>')

    def test_internal_never_requested(self):
        with mock.patch.object(url_safety.requests, 'get') as get:
            with self.assertRaises(UnsafeUrlError):
                url_safety.safe_get('http://127.0.0.1:8000/', resolver=HOSTS)
        get.assert_not_called()

    def test_size_limit(self):
        with mock.patch.object(url_safety.requests, 'get', lambda url, **kw: FakeResponse(200, body=b'x' * 20)):
            with self.assertRaises(UnsafeUrlError):
                url_safety.fetch_bytes('https://www.ign.es/wms', max_bytes=10, resolver=HOSTS)


@override_settings(BASE_URL='https://gvsig.example.org')
class CapabilitiesViewsTest(SimpleTestCase):

    def test_ows_get_capabilities_rejects_internal_without_connecting(self):
        from gvsigol_services import views
        with mock.patch.object(url_safety.requests, 'get') as get, \
                mock.patch.object(views, 'WebMapService') as wms:
            data = views.ows_get_capabilities('http://169.254.169.254/latest/', 'WMS', None, 'x')
        self.assertEqual(data['response'], '500')
        self.assertTrue(data['message'])
        get.assert_not_called()
        wms.assert_not_called()

    def test_public_get_capabilities_endpoint_protected(self):
        from gvsigol_services import views
        request = RequestFactory().get('/gvsigonline/services/get_capabilities/',
                                       {'url': 'http://127.0.0.1:8080/geoserver/wms', 'type': 'WMS'})
        with mock.patch.object(url_safety.requests, 'get') as get:
            response = views.get_capabilities(request)
        self.assertIn(b'"500"', response.content)
        get.assert_not_called()

    def test_external_layer_add_requires_login(self):
        from django.contrib.auth.models import AnonymousUser
        from gvsigol_services import views
        request = RequestFactory().post('/gvsigonline/services/external_layer_add/', {'type': 'WMS'})
        request.user = AnonymousUser()
        response = views.external_layer_add(request)
        self.assertEqual(response.status_code, 302)
        self.assertIn('next=', response['Location'])
