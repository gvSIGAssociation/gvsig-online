# -*- coding: utf-8 -*-
"""Geocodificador: consultas con parámetros, acceso por proyecto, administración y búsqueda.

Sin red y sin conexiones a almacenes de datos: las consultas y las respuestas HTTP son simuladas.
"""
import json
from io import StringIO
from threading import Barrier, Event
from unittest import mock

import psycopg2
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from gvsigol_core.models import Project
from gvsigol_services.models import Datastore, Server, Workspace

from . import access, settings, views
from .cartociudad import Cartociudad
from .cartociudad2 import CartoCiudad2
from .geocoder import Geocoder
from .geocoder_postgres import ConnectionPool, GeocoderPostgres
from .models import Provider


def fake_postgres(*providers):
    """GeocoderPostgres sin almacén: cada proveedor responde una fila."""
    geocoder = GeocoderPostgres.__new__(GeocoderPostgres)
    geocoder.urls = settings.GEOCODING_PROVIDER['postgres']
    geocoder.providers = list(providers)
    geocoder.pool = mock.Mock()
    geocoder.pool.fetchall.side_effect = lambda params, query, args: [
        ('Calle %s' % params, 7, -0.3, 39.4, '{}')[:2 if query in ('search', 'similar') else 5]]
    for p in providers:
        p.connection_params = p.pk
        p.similar_query = 'similar'
        p.search_query, p.find_query, p.find_by_text_query, p.reverse_query = 'search', 'find', 'text', 'reverse'
    return geocoder


class TokenAuth(BaseAuthentication):
    def authenticate(self, request):
        value = request.META.get('HTTP_AUTHORIZATION', '')
        if value.startswith('Bearer '):
            return get_user_model().objects.get(username=value[7:]), None
        raise AuthenticationFailed()


class GeocodingSecurityTest(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_user('geo_admin', is_superuser=True, is_staff=True)
        self.owner = User.objects.create_user('geo_owner')
        self.other = User.objects.create_user('geo_other', is_staff=True)
        self.private = Project.objects.create(name='geo_priv', title='p', description='', is_public=False,
                                              created_by='geo_owner')
        self.public = Project.objects.create(name='geo_pub', title='p', description='', is_public=True,
                                             created_by='geo_admin')
        Provider.objects.all().delete()  # por si la base de datos ya tiene proveedores
        params = json.dumps({'datastore_id': 999999, 'resource': 't', 'id_field': 'gid',
                             'text_field': 'name', 'geom_field': 'geom'})
        self.p_priv = Provider.objects.create(type='postgres', category='c', params=params, order=1)
        self.p_priv.projects.set([self.private])
        self.p_pub = Provider.objects.create(type='postgres', category='c', params=params, order=2)
        self.p_pub.projects.set([self.public])
        self.ids = {self.p_priv.pk, self.p_pub.pk}
        self.postgres = fake_postgres(self.p_priv, self.p_pub)
        geocoder = Geocoder()
        geocoder.geocoders = [{'postgres': self.postgres}]
        for patch in (mock.patch.object(views, '_cached_geocoder', (views._providers_config(), geocoder)),
                      mock.patch('gvsigol_core.utils.auth_backend.get_roles', return_value=[]),
                      mock.patch.object(access.api_settings, 'DEFAULT_AUTHENTICATION_CLASSES', [TokenAuth], create=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def request(self, method='get', data=None, user=None, **extra):
        request = getattr(RequestFactory(), method)('/', data or {}, **extra)
        request.user = user or AnonymousUser()
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    # ---- inyección SQL
    def test_reverse_uses_parameters(self):
        self.postgres.reverse(['-0.3', '39.4'], True, 'es')
        self.assertEqual([c[0] for c in self.postgres.pool.fetchall.call_args_list],
                         [(self.p_priv.pk, 'reverse', (-0.3, 39.4)), (self.p_pub.pk, 'reverse', (-0.3, 39.4))])

    def test_injected_coordinates_are_rejected(self):
        for coord in ("0 0)'::geometry LIMIT 1) s; SELECT 1; --,0", 'nan,0', '1', ''):
            response = views.get_location_address(
                self.request('post', {'coord': coord, 'type': 'postgres'}, user=self.admin))
            self.assertEqual(response.status_code, 400, coord)
        with self.assertRaises(ValueError):
            self.postgres.reverse(["0); SELECT 1; --", '0'], True, 'es')
        self.postgres.pool.fetchall.assert_not_called()

    # ---- acceso
    def search_ids(self, request):
        data = json.loads(views.search_candidates(request).content)
        return {s['provider_id'] for s in data['suggestions']}

    def test_search_is_limited_to_readable_projects(self):
        self.assertEqual(self.search_ids(self.request(data={'q': 'x'})), {self.p_pub.pk})
        self.assertEqual(self.search_ids(self.request(data={'q': 'x'}, user=self.other)), {self.p_pub.pk})
        self.assertEqual(self.search_ids(self.request(data={'q': 'x'}, user=self.owner)), self.ids)
        self.assertEqual(self.search_ids(self.request(data={'q': 'x'}, user=self.admin)), self.ids)

    def test_spa_token_identifies_the_user(self):
        request = self.request(data={'q': 'x'}, HTTP_AUTHORIZATION='Bearer geo_owner')
        self.assertEqual(self.search_ids(request), self.ids)
        request = self.request(data={'q': 'x'}, HTTP_AUTHORIZATION='JWT null')
        self.assertEqual(self.search_ids(request), {self.p_pub.pk})

    def test_search_by_type_skips_forbidden_providers(self):
        other = mock.Mock(spec=['geocode'])
        other.geocode.return_value = [{'provider_id': 'nominatim'}]
        views._cached_geocoder[1].geocoders.append({'nominatim': other})
        data = {'q': 'x', 'providers': 'postgres'}
        self.assertEqual(self.search_ids(self.request(data=data)), {self.p_pub.pk})
        other.geocode.assert_not_called()
        self.assertEqual(self.search_ids(self.request(data={'q': 'x', 'providers': 'nominatim'})), {'nominatim'})

    def test_reverse_is_limited(self):
        request = self.request('post', {'coord': '-0.3,39.4', 'type': 'postgres'})
        self.assertEqual([a['address'] for a in json.loads(views.get_location_address(request).content)],
                         ['Calle %s' % self.p_pub.pk])

    def find(self, suggestion, **extra):
        data = {'address[%s]' % k: v for k, v in suggestion.items()}
        return json.loads(views.find_candidate(self.request('post', data, **extra)).content)['address']

    def test_signed_suggestion_can_be_resolved_without_session(self):
        found = json.loads(views.search_candidates(self.request(data={'q': 'x'}, user=self.owner)).content)
        suggestion = next(s for s in found['suggestions'] if s['provider_id'] == self.p_priv.pk)
        self.assertEqual(self.find(suggestion, HTTP_AUTHORIZATION='JWT null')['address'], suggestion['address'])
        self.postgres.pool.fetchall.reset_mock()
        self.find(dict(suggestion, address='Otra calle'))       # la firma es de otra dirección
        self.find(dict(suggestion, token='falsa'))
        self.assertNotIn(self.p_priv.pk, [c[0][0] for c in self.postgres.pool.fetchall.call_args_list])

    # ---- administración
    def test_list_does_not_delete_and_flags_broken(self):
        with mock.patch.object(views, 'render', return_value=HttpResponse()) as render:
            views.provider_list(self.request(user=self.admin))
        providers = list(render.call_args[0][2]['providers'])
        self.assertEqual({p.pk for p in providers}, self.ids)
        self.assertTrue(all(p.is_broken and str(p) for p in providers))

    def test_delete_requires_post(self):
        self.assertEqual(views.provider_delete(self.request(user=self.admin), self.p_pub.pk).status_code, 405)
        self.assertTrue(Provider.objects.filter(pk=self.p_pub.pk).exists())
        views.provider_delete(self.request('post', user=self.admin), self.p_pub.pk)
        self.assertFalse(Provider.objects.filter(pk=self.p_pub.pk).exists())

    def test_broken_provider_does_not_stop_the_rest(self):
        Provider.objects.create(type='icv', category='icv', params='{}', order=3)
        self.assertEqual([list(g)[0] for g in views.get_geocoder().geocoders], ['icv'])

    def test_no_google_key_in_settings(self):
        self.assertEqual(settings.GEOCODING_PROVIDER['googlemaps']['key'], '')

    # ---- Solr
    def test_solr_response_is_decoded_and_filtered(self):
        user_provider = mock.Mock(type='user', pk=5, image='i.png')
        geocoder = Cartociudad(user_provider, 'user')
        rows = [{'source': 'user', 'resource': 'user-5', 'text': 'Peñíscola'},
                {'source': 'user', 'resource': 'user-6'}, {'source': 'cartociudad', 'resource': 'cartociudad-1'}]
        for body in ('callback(%s)', '%s'):
            content = (body % json.dumps(rows, ensure_ascii=False)).encode('utf-8')
            with mock.patch('gvsigol_plugin_geocoding.cartociudad.requests.get',
                            return_value=mock.Mock(status_code=200, content=content)):
                found = geocoder.get_json_from_url('http://solr', {})
            self.assertEqual([r['resource'] for r in found], ['user-5', 'cartociudad-1'])
            self.assertEqual((found[0]['text'], found[0]['image']), ('Peñíscola', 'i.png'))
        self.assertIsNone(geocoder.subset(set()))

    # ---- F1: configuración, permisos y proveedores obsoletos
    def test_changes_from_another_process_are_applied(self):
        before = views.get_geocoder()
        self.assertIs(views.get_geocoder(), before)
        provider = Provider.objects.create(type='icv', category='icv', params='{}', order=3)
        self.assertIn('icv', [list(g)[0] for g in views.get_geocoder().geocoders])
        Provider.objects.filter(pk=provider.pk).update(is_active=False)
        self.assertNotIn('icv', [list(g)[0] for g in views.get_geocoder().geocoders])

    def test_order_is_respected(self):
        Provider.objects.create(type='icv', category='a', params='{}', order=9)
        Provider.objects.create(type='new_cartociudad', category='b', params='{}', order=3)
        self.assertEqual([list(g)[0] for g in views.get_geocoder().geocoders], ['new_cartociudad', 'icv'])

    def test_staff_cannot_manage_providers(self):
        pk = self.p_pub.pk
        for view, args in ((views.provider_update, (pk,)), (views.provider_update_order, (pk, 5)),
                           (views.provider_delete, (pk,)), (views.provider_full_import, (pk,)),
                           (views.provider_delta_import, (pk,)), (views.provider_import_status, (pk,))):
            with mock.patch('gvsigol_auth.utils.render', return_value=HttpResponse('illegal')):
                self.assertEqual(view(self.request('post', user=self.other), *args).content, b'illegal', view.__name__)
        self.assertEqual(Provider.objects.get(pk=pk).order, 2)

    def test_solr_types_cannot_be_added(self):
        with mock.patch.object(views, 'render', return_value=HttpResponse()) as render:
            views.provider_add(self.request('post', {'type': 'user', 'category': 'x'}, user=self.admin))
        self.assertFalse(Provider.objects.filter(type='user').exists())
        self.assertTrue(render.call_args[0][2]['form'].errors)

    def test_index_error_is_reported(self):
        with mock.patch.object(views, 'create_search_index', side_effect=Exception('sin permiso')):
            response = views.provider_full_import(self.request('post', user=self.admin), self.p_pub.pk)
        self.assertEqual(response.status_code, 500)
        self.assertIn('sin permiso', response.content.decode())
        for result, expected in (((False, False), 'none'), ((True, False), 'none'), ((True, True), 'complete')):
            with mock.patch.object(views, 'search_status', return_value=result):
                response = views.provider_import_status(self.request('post', user=self.admin), self.p_pub.pk)
            self.assertEqual(json.loads(response.content)['status'], expected)

    def test_migrate_solr_providers(self):
        def run(*args):
            with mock.patch('gvsigol_plugin_geocoding.management.commands.migrate_solr_providers.create_search_index') as index:
                call_command('migrate_solr_providers', *args, stdout=StringIO(), stderr=StringIO())
            return index
        workspace = Workspace.objects.create(name='geo_ws', uri='x', server=Server.objects.first())
        store = Datastore.objects.create(workspace=workspace, name='geo_ds', type='v_PostGIS', connection_params='{}')
        good = Provider.objects.create(type='user', params=json.dumps({'datastore_id': store.pk, 'resource': 't'}))
        good.projects.set([self.private])
        broken = Provider.objects.create(type='user', params='{"datastore_id": 999999}')
        solr = Provider.objects.create(type='cartociudad', params=json.dumps({'datastore_id': store.pk}))
        types = lambda: [Provider.objects.get(pk=p.pk).type for p in (good, broken, solr)]
        run('--cartociudad').assert_not_called()
        self.assertEqual(types(), ['user', 'user', 'cartociudad'])
        run('--apply').assert_called_once()
        self.assertEqual(types(), ['postgres', 'user', 'cartociudad'])
        self.assertEqual(list(good.projects.all()), [self.private])
        run('--apply', '--cartociudad')
        self.assertEqual(types(), ['postgres', 'user', 'new_cartociudad'])


class SearchTest(SimpleTestCase):
    def test_providers_are_searched_at_once_and_late_ones_are_dropped(self):
        release = Event()
        barrier = Barrier(2, timeout=5)  # solo se supera si las dos búsquedas coinciden

        class Fake():
            def __init__(self, name, action):
                self.name, self.action = name, action

            def geocode(self, query, exactly_one):
                self.action()
                return [self.name]

        geocoder = Geocoder()
        geocoder.geocoders = [{'a': Fake('a', barrier.wait)}, {'late': Fake('late', lambda: release.wait(5))},
                              {'fails': Fake('fails', lambda: 1 / 0)}, {'b': Fake('b', barrier.wait)}]
        with mock.patch('gvsigol_plugin_geocoding.geocoder.SEARCH_TIMEOUT', 0.5):
            self.assertEqual(geocoder.search_candidates('x')['suggestions'], ['a', 'b'])
        release.set()

    def test_find_uses_provider_and_id(self):
        geocoder = fake_postgres(mock.Mock(pk=1, category='c'), mock.Mock(pk=2, category='c'))
        address = {'address[address]': 'Mayor', 'address[category]': 'c', 'address[id]': '8', 'address[provider_id]': '2'}
        self.assertEqual(geocoder.find(json.dumps(address), True)['provider_id'], 2)
        geocoder.pool.fetchall.assert_called_once_with(2, 'find', ('8', 'Mayor'))
        geocoder.pool.fetchall.reset_mock()
        geocoder.find(json.dumps({'address[address]': 'Mayor', 'address[category]': 'c'}), True)
        geocoder.pool.fetchall.assert_called_once_with(1, 'text', ('Mayor',))

    def test_search_by_contained_text(self):
        geocoder = fake_postgres(mock.Mock(pk=1, category='c'))
        self.assertEqual(geocoder.geocode('  ', False), [])
        geocoder.pool.fetchall.assert_not_called()
        geocoder.geocode('be', False)
        geocoder.geocode(' 50%_a ', False)
        (_p, short, _a), (_p, query, args) = [c[0] for c in geocoder.pool.fetchall.call_args_list]
        self.assertEqual((short, query), ('similar', 'search'))
        self.assertEqual(args, {'q': '50%_a', 'starts': '50\\%\\_a%', 'word': '% 50\\%\\_a%', 'contains': '%50\\%\\_a%'})

    def test_community_does_not_replace_province(self):
        params = {'provincia_filter': 'Lugo', 'comunidad_autonoma_filter': 'Galicia'}
        geocoder = CartoCiudad2(mock.Mock(params=json.dumps(params), category='c'))
        with mock.patch.object(CartoCiudad2, 'get_json_from_url', return_value=[]) as get:
            geocoder.geocode('x', False)
        self.assertEqual({k: get.call_args[0][1][k] for k in params}, params)

    def test_pool_reuses_and_replaces_dropped_connections(self):
        params = {'host': 'h', 'port': 1, 'database': 'd', 'user': 'u', 'passwd': 'p'}
        first, second = mock.MagicMock(closed=0), mock.MagicMock(closed=0)
        for connection, rows in ((first, ['a']), (second, ['b'])):
            connection.cursor.return_value.__enter__.return_value.fetchall.return_value = rows
        with mock.patch('gvsigol_plugin_geocoding.geocoder_postgres.psycopg2.connect', side_effect=[first, second]) as connect:
            pool = ConnectionPool()
            self.assertEqual([pool.fetchall(params, 'q', ()) for _i in range(2)], [['a'], ['a']])
            self.assertEqual(connect.call_count, 1)

            def dropped(*args):
                first.closed = 2
                raise psycopg2.OperationalError('server closed the connection')
            first.cursor.return_value.__enter__.return_value.execute.side_effect = dropped
            self.assertEqual(pool.fetchall(params, 'q', ()), ['b'])
            self.assertEqual(connect.call_count, 2)
