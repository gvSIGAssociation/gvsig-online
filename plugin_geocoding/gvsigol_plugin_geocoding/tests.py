# -*- coding: utf-8 -*-
"""Geocodificador: consultas con parámetros, acceso por proyecto, administración y búsqueda.

Sin red y sin conexiones a almacenes de datos: las consultas y las respuestas HTTP son simuladas.
"""
import json
import logging
from datetime import timedelta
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
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from gvsigol_core.models import Project
from gvsigol_services.models import Datastore, Server, Workspace

from . import access, api, cache, service, settings, test_contract, views
from .cartociudad import Cartociudad
from .cartociudad2 import CartoCiudad2
from .geocoder import Geocoder
from .geocoder_postgres import ConnectionPool, GeocoderPostgres
from .models import CachedResponse, Provider
from .nominatim import Nominatim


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


class ProvidersTestCase(TestCase):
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
        for patch in (mock.patch.object(service, '_cached_geocoder', (service._providers_config(), geocoder)),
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


class GeocodingSecurityTest(ProvidersTestCase):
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
        other = mock.Mock(spec=['geocode', 'subset'])
        other.subset.side_effect = lambda ids, types: other if not types or 'nominatim' in types else None
        other.geocode.return_value = [{'provider_id': 'nominatim'}]
        service._cached_geocoder[1].geocoders.append({'nominatim': other})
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
        geocoder = Cartociudad(user_provider)
        rows = [{'source': 'user', 'resource': 'user-5', 'text': 'Peñíscola'},
                {'source': 'user', 'resource': 'user-6'}, {'source': 'cartociudad', 'resource': 'cartociudad-1'}]
        for body in ('callback(%s)', '%s'):
            content = (body % json.dumps(rows, ensure_ascii=False)).encode('utf-8')
            with mock.patch('gvsigol_plugin_geocoding.base.requests.get',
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

    def test_etl_reverse_without_result_fails(self):
        # GeoETL escribe lo que recibe: un «Not found» acabaría en los datos del cliente
        for provider_type in ('generic', 'ide_uy', 'uy_sudir', 'nominatim'):
            fake = mock.Mock(**{'lookup.return_value': None})
            geocoder = Geocoder()
            with self.subTest(provider_type), mock.patch.object(Provider.objects, 'get'), \
                    mock.patch.object(geocoder, 'add_provider'), mock.patch.object(geocoder, 'get', return_value=fake):
                self.assertRaises(LookupError, geocoder.geocoding_reverse_from_etl, 1, 2, provider_type)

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


class ServiceTest(TestCase):
    """service.py con un proveedor de cada tipo y las respuestas simuladas de test_contract.py."""

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        Provider.objects.all().delete()

    def provider(self, provider_type, mode='ok'):
        params, answers = test_contract.CASES[provider_type]
        provider = Provider.objects.create(type=provider_type, category='Cat', params=json.dumps(params))
        services = test_contract.FakeServices(answers, mode)
        nominatim = 'gvsigol_plugin_geocoding.nominatim.Nominatim_geocoder.'
        for patch in (mock.patch('requests.get', services.get),
                      mock.patch(nominatim + 'geocode', services.nominatim('search')),
                      mock.patch(nominatim + 'reverse', services.nominatim('reverse'))):
            patch.start()
            self.addCleanup(patch.stop)
        return provider

    def test_same_format_for_every_type(self):
        keys = {'provider_id', 'provider_name', 'label', 'lon', 'lat', 'geometry', 'properties'}
        for provider_type in set(test_contract.CASES) - {'cartociudad'}:
            with self.subTest(provider_type):
                provider = self.provider(provider_type)
                found = service.search(' calle colon ', {provider.pk})
                self.assertTrue(found)
                for result in found:
                    self.assertEqual(set(result), keys | {'ref'})
                detail = service.resolve(found[0]['ref'])
                reverse = service.reverse(-0.3763, 39.4699, {provider.pk})
                for result in detail + reverse:
                    self.assertEqual(set(result), keys)
                    self.assertEqual((result['provider_id'], result['provider_name']), (provider.pk, 'Cat'))
                    self.assertIsInstance(result['lon'], float)
                    self.assertTrue(result['label'])
                self.assertTrue(detail and reverse)
                json.dumps([found, detail, reverse])

    def test_unknown_position_is_none_until_resolved(self):
        provider = self.provider('new_cartociudad')
        street, portal = service.search('calle colon', {provider.pk})
        self.assertEqual((street['lon'], street['lat']), (None, None))
        self.assertEqual((portal['lon'], portal['lat']), (-6.003, 38.404))
        detail = service.resolve(street['ref'])[0]
        self.assertEqual((detail['label'], detail['lon'], detail['geometry']['type']),
                         ('CALLE COLÓN, València', -0.3711, 'LineString'))
        self.assertEqual(service.reverse(-0.37, 39.46, {provider.pk})[0]['label'], 'PLAZA AJUNTAMENT, 23, València')

    def test_nothing_found(self):
        for provider_type in set(test_contract.CASES) - {'cartociudad'}:
            for mode in ('empty', 'error', 'down'):
                with self.subTest(provider_type + ' ' + mode):
                    ids = {self.provider(provider_type, mode).pk}
                    self.assertEqual((service.search('x', ids), service.reverse(0, 0, ids)), ([], []))

    def test_only_given_providers(self):
        provider = self.provider('icv')
        self.assertEqual((service.search('x', set()), service.search('  ', {provider.pk})), ([], []))
        self.assertEqual(service.reverse(0, 0, {provider.pk + 1}), [])

    def test_bad_input(self):
        provider = self.provider('icv')
        ref = service.search('x', {provider.pk})[0]['ref']
        for bad in (ref[:-1] + ('a' if ref[-1] != 'a' else 'b'), 'x', '', None):
            with self.assertRaises(service.InvalidRef):
                service.resolve(bad)
        for lon, lat in ((200, 0), (0, -91), ('nan', 0), ('x', 0)):
            with self.assertRaises(ValueError):
                service.reverse(lon, lat, {provider.pk})
        provider.delete()
        self.assertEqual(service.resolve(ref), [])

    def test_repeated_names_are_resolved_by_id(self):
        providers = [Provider.objects.create(type='postgres', category='c', params='{}') for _i in range(2)]
        postgres = fake_postgres(*providers)
        geocoder = Geocoder()
        geocoder.geocoders = [{'postgres': postgres}]
        with mock.patch.object(service, 'get_geocoder', return_value=geocoder):
            found = service.search('calle', {p.pk for p in providers})
            detail = service.resolve(found[1]['ref'])
        self.assertEqual([r['provider_id'] for r in found], [p.pk for p in providers])
        self.assertEqual([r['provider_id'] for r in detail], [providers[1].pk])
        self.assertEqual(postgres.pool.fetchall.call_args[0][1:], ('find', ('7', found[1]['label'])))


class VisibleProvidersTest(ProvidersTestCase):
    def test_visible_providers(self):
        icv = Provider.objects.create(type='icv', params='{}')
        Provider.objects.create(type='icv', params='{}', is_active=False)
        icv.projects.set([self.private])
        visible = access.visible_provider_ids
        public, private = {icv.pk, self.p_pub.pk}, {icv.pk, self.p_priv.pk}
        self.assertEqual(visible(), public)
        self.assertEqual(visible(self.request()), public)
        self.assertEqual(visible(self.request(user=self.owner)), public | private)
        # con proyecto, solo los suyos y si el usuario puede verlo
        self.assertEqual(visible(self.request(user=self.owner), self.private.pk), private)
        self.assertEqual(visible(self.request(user=self.other), self.private.pk), set())
        self.assertEqual(visible(self.request(), self.public.pk), {self.p_pub.pk})
        self.assertEqual(visible(project_id=self.private.pk), private)
        self.assertEqual(visible(self.request(user=self.admin), 0), set())


class ApiTest(ProvidersTestCase):
    def setUp(self):
        super().setUp()
        throttle = mock.patch.object(api.GeocodingThrottle, 'allow_request', return_value=True)
        throttle.start()
        self.addCleanup(throttle.stop)

    def call(self, view, data=None, method='get', status=200, **extra):
        response = view.as_view()(self.request(method, data, **extra))
        self.assertEqual(response.status_code, status, response.data)
        response.render()
        return json.loads(response.content).get('results')

    def providers(self, **kwargs):
        return {p['id'] for p in self.call(api.ProvidersView, **kwargs)}

    def test_session_and_token_users(self):
        self.assertEqual(self.providers(), {self.p_pub.pk})
        self.assertEqual(self.providers(user=self.owner), self.ids)
        self.assertEqual(self.providers(HTTP_AUTHORIZATION='Bearer geo_owner'), self.ids)
        self.assertEqual(self.providers(HTTP_AUTHORIZATION='JWT null'), {self.p_pub.pk})

    def test_project_and_providers_limit_the_search(self):
        data = {'q': 'x', 'project': self.private.pk}
        self.assertEqual([r['provider_id'] for r in self.call(api.SearchView, data, user=self.owner)], [self.p_priv.pk])
        self.call(api.SearchView, data, status=404)
        data = {'q': 'x', 'providers': '%s,%s' % (self.p_priv.pk, self.p_pub.pk)}
        self.assertEqual([r['provider_id'] for r in self.call(api.SearchView, data)], [self.p_pub.pk])

    def test_search_then_resolve_and_reverse(self):
        result = self.call(api.SearchView, {'q': 'x'})[0]
        self.assertIsNone(result['lon'])
        found = self.call(api.ResolveView, {'ref': result['ref']}, 'post')
        self.assertEqual([(r['lon'], r['lat']) for r in found], [(-0.3, 39.4)])
        self.assertEqual(len(self.call(api.ReverseView, {'lon': -0.3, 'lat': 39.4})), 1)

    def test_bad_requests(self):
        for view, data, method in (
                (api.SearchView, {'q': 'x' * 201}, 'get'), (api.SearchView, {'q': 'x', 'project': 'a'}, 'get'),
                (api.SearchView, {'q': 'x', 'providers': '1,9999999999999'}, 'get'), (api.ReverseView, {'lon': 1}, 'get'),
                (api.ReverseView, {'lon': 'nan', 'lat': 1}, 'get'), (api.ResolveView, {'ref': 'x'}, 'post'),
                (api.ResolveView, {}, 'post')):
            self.call(view, data, method, status=400)


class NewProjectsTest(ProvidersTestCase):
    def new_project_providers(self):
        project = Project.objects.create(name='geo_new', title='n', description='', is_public=True, created_by='x')
        project.save()  # guardar otra vez no asigna nada
        return set(project.providers.values_list('id', flat=True))

    def test_only_marked_providers_are_added(self):
        Provider.objects.create(type='icv', params='{}')
        marked = Provider.objects.create(type='nominatim', params='{}', include_new_projects=True)
        Provider.objects.filter(pk=self.p_priv.pk).update(include_new_projects=True)  # tabla propia: nunca
        self.assertEqual(self.new_project_providers(), {marked.pk})

    def test_failure_does_not_prevent_creating_the_project(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        Provider.objects.create(type='nominatim', params='{}', include_new_projects=True)
        with mock.patch('gvsigol_plugin_geocoding.signals.Provider.objects.filter', side_effect=psycopg2.Error):
            self.assertEqual(self.new_project_providers(), set())

    def test_form(self):
        provider = Provider.objects.create(type='nominatim', category='n', params='{}')
        for mode, checkbox, expected in (('all', {}, False), ('all', {'include_new_projects': 'on'}, True),
                                         ('by_project', {'include_new_projects': 'on', 'projects': self.public.pk}, False)):
            data = dict({'provider-type': 'nominatim', 'category': 'n', 'params': '{}', 'project_mode': mode}, **checkbox)
            response = views.provider_update(self.request('post', data, user=self.admin), provider.pk)
            self.assertEqual(response.status_code, 302)
            provider.refresh_from_db()
            self.assertIs(provider.include_new_projects, expected)


class CacheTest(TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        rate = mock.patch.object(Nominatim, '_respect_rate_limit')
        rate.start()
        self.addCleanup(rate.stop)

    def search(self, *queries, url='', answer=None):
        geocoder = Nominatim(Provider(id=1, type='nominatim', category='c', params=json.dumps({'url': url}), image='i'))
        call = mock.Mock(side_effect=answer or (lambda query, **k: [test_contract.FakeLocation('geo_test Colón')]))
        with mock.patch('gvsigol_plugin_geocoding.nominatim.Nominatim_geocoder.geocode', call):
            return [geocoder.geocode(query) for query in queries], call.call_count

    def test_repeated_searches_ask_once(self):
        (first, second), calls = self.search('geo_test  Colón', 'GEO_TEST colón ')
        self.assertEqual((calls, first[0]['address']), (1, 'geo_test Colón'))
        self.assertEqual(first, second)

    def test_own_server_is_always_asked(self):
        self.assertEqual(self.search('geo_test', 'geo_test', url='https://example.org/nominatim')[1], 2)

    def test_errors_are_not_cached(self):
        (found,), calls = self.search('geo_test', answer=[ValueError('down')])
        self.assertEqual((found, calls), ([], 1))
        self.assertEqual(len(self.search('geo_test')[0][0]), 1)

    def test_works_without_the_table(self):
        with mock.patch.object(CachedResponse.objects, 'filter', side_effect=psycopg2.Error), \
                mock.patch.object(CachedResponse.objects, 'update_or_create', side_effect=psycopg2.Error):
            results, calls = self.search('geo_test', 'geo_test')
        self.assertEqual((calls, [len(r) for r in results]), (2, [1, 1]))

    def test_purge(self):
        CachedResponse.objects.all().delete()
        now = timezone.now()
        for i in range(-1, 4):
            CachedResponse.objects.create(key=str(i), value='[]', expires=now + timedelta(hours=i or 1, minutes=i))
        with mock.patch.object(cache, 'MAX_ROWS', 2):
            cache.purge()
        self.assertEqual(set(CachedResponse.objects.values_list('key', flat=True)), {'2', '3'})
