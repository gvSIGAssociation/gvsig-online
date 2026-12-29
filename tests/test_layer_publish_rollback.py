# -*- coding: utf-8 -*-
"""Una capa nunca debe quedar publicada en GeoServer sin sus permisos (refs #15021)."""
from unittest import mock

from django.test import SimpleTestCase

from gvsigol_services import rest_geoserver, views
from gvsigol_services.authorization import PlainAuthorizationService
from gvsigol_services.backend_geoserver import Geoserver


def response(status):
    return mock.Mock(status_code=status, content=b'')


def fake_server(published=False):
    server = mock.MagicMock()
    server.is_layer_published.return_value = published
    server.getAuthorizationService.return_value = PlainAuthorizationService()
    session = server.rest_catalog.get_session.return_value
    session.put.return_value = response(200)
    session.post.return_value = response(200)
    return server, session


def fake_datastore():
    datastore = mock.MagicMock(type='v_PostGIS')
    datastore.name = 'ds'
    datastore.workspace.name = 'ws'
    return datastore


class LayerPublishTestCase(SimpleTestCase):
    def setUp(self):
        for target, kwargs in (
                ('gvsigol_services.authorization.get_admin_role', {'return_value': 'ADMIN'}),
                ('gvsigol_services.authorization.to_provider_rolename', {'side_effect': lambda r, provider=None: r}),
                ('gvsigol_services.views.time.sleep', {})):
            patcher = mock.patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)


class AccessRulesTests(LayerPublishTestCase):
    def _set_rules(self, method, put, post):
        server, session = fake_server()
        session.put.return_value = response(put)
        session.post.return_value = response(post)
        layer = mock.MagicMock(public=False)
        layer.name = 'capa'
        layer.datastore.workspace.name = 'ws'
        with mock.patch('gvsigol_services.authorization.geographic_servers.get_instance') as instance:
            instance.return_value.get_server_by_id.return_value = server
            getattr(PlainAuthorizationService(), method)(layer, ['ROL'])
        return session

    def test_rejected_rules_raise(self):
        for method in ('set_layer_read_rules', 'set_layer_write_rules'):
            for put, post in ((500, 200), (401, 200), (409, 500)):
                with self.subTest(method=method, put=put, post=post):
                    with self.assertRaises(rest_geoserver.FailedRequestError):
                        self._set_rules(method, put, post)

    def test_new_rule_is_added_when_missing(self):
        for method in ('set_layer_read_rules', 'set_layer_write_rules'):
            with self.subTest(method=method):
                self.assertEqual(self._set_rules(method, 409, 200).post.call_count, 1)


class ProtectResourceTests(LayerPublishTestCase):
    def test_new_resource_is_restricted_to_admin(self):
        server, session = fake_server()
        PlainAuthorizationService().protect_resource(server, 'ws', 'capa')
        self.assertEqual([c[1]['json'] for c in session.put.call_args_list],
                         [{'ws.capa.r': 'ADMIN'}, {'ws.capa.w': 'ADMIN'}])

    def test_rules_of_existing_layer_are_kept(self):
        server, session = fake_server(published=True)
        session.post.return_value = response(409)
        PlainAuthorizationService().protect_resource(server, 'ws', 'capa')
        session.put.assert_not_called()

    def test_force_overwrites_the_rules(self):
        server, session = fake_server(published=True)
        PlainAuthorizationService().protect_resource(server, 'ws', 'capa', force=True)
        self.assertEqual(session.put.call_count, 2)


class IsLayerPublishedTests(SimpleTestCase):
    def test_only_404_means_not_published(self):
        gs = mock.MagicMock()
        get = gs.rest_catalog.get_session.return_value.get
        get.return_value = response(200)
        self.assertTrue(Geoserver.is_layer_published(gs, 'ws', 'capa'))
        get.return_value = response(404)
        self.assertFalse(Geoserver.is_layer_published(gs, 'ws', 'capa'))
        get.return_value = response(500)
        with self.assertRaises(rest_geoserver.FailedRequestError):
            Geoserver.is_layer_published(gs, 'ws', 'capa')


class DoAddLayerTests(LayerPublishTestCase):
    def test_layer_is_protected_before_being_created(self):
        server, session = fake_server()
        order = []
        session.put.side_effect = lambda *a, **k: order.append('rule') or response(200)
        server.createResource.side_effect = lambda *a, **k: order.append('create')
        views.do_add_layer(server, fake_datastore(), 'capa', 'Capa', True, {})
        self.assertEqual(order, ['rule', 'rule', 'create'])

    def test_layer_is_not_created_if_it_cannot_be_protected(self):
        server, session = fake_server()
        session.put.return_value = response(500)
        with self.assertRaises(rest_geoserver.FailedRequestError):
            views.do_add_layer(server, fake_datastore(), 'capa', 'Capa', True, {})
        server.createResource.assert_not_called()

    def test_resource_is_deleted_if_queryable_fails(self):
        server, _session = fake_server()
        server.setQueryable.side_effect = rest_geoserver.FailedRequestError(500, 'x')
        with self.assertRaises(rest_geoserver.FailedRequestError):
            views.do_add_layer(server, fake_datastore(), 'capa', 'Capa', True, {})
        self.assertEqual(server.deleteResource.call_args[0][2].name, 'capa')
        self.assertIs(server.deleteResource.call_args[1]['purge'], False)

    def test_existing_resource_is_not_deleted_if_creation_fails(self):
        server, session = fake_server(published=True)
        session.post.return_value = response(409)
        server.createResource.side_effect = rest_geoserver.FailedRequestError(500, 'already exists')
        with self.assertRaises(rest_geoserver.FailedRequestError):
            views.do_add_layer(server, fake_datastore(), 'capa', 'Capa', True, {})
        server.deleteResource.assert_not_called()


class RollbackTests(LayerPublishTestCase):
    def _rollback(self, server):
        layer = mock.MagicMock(pk=7, thumbnail=None)
        with mock.patch('gvsigol_services.views.core_utils.toc_remove_layer'), \
                mock.patch('gvsigol_services.views.Layer') as model:
            error = views._rollback_layer_publication(server, fake_datastore(), 'capa', layer, mock.MagicMock())
        model.objects.filter.assert_called_once_with(pk=7)
        model.objects.filter.return_value.delete.assert_called_once_with()
        return error

    def test_deleted_layer(self):
        server, session = fake_server(published=False)
        self.assertIsNone(self._rollback(server))
        server.deleteLayerRules.assert_called_once()
        session.put.assert_not_called()

    def test_layer_in_a_group_is_deleted_by_its_qualified_name(self):
        server, _session = fake_server()
        server.is_layer_published.side_effect = [True, False]
        self.assertIsNone(self._rollback(server))
        server.getGsconfig.return_value.get_layer.assert_called_once_with('ws:capa')
        server.getGsconfig.return_value.delete.assert_called_once()

    def test_undeleted_layer_is_restricted_and_keeps_its_rules(self):
        server, session = fake_server(published=True)
        self.assertTrue(self._rollback(server))
        self.assertEqual(session.put.call_count, 2)
        server.deleteLayerRules.assert_not_called()

    def test_unknown_state_is_treated_as_not_deleted(self):
        server, session = fake_server()
        server.is_layer_published.side_effect = rest_geoserver.FailedRequestError(500, 'x')
        self.assertTrue(self._rollback(server))
        self.assertEqual(session.put.call_count, 2)
        server.deleteLayerRules.assert_not_called()
