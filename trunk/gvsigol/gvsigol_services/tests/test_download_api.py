from django.test import SimpleTestCase, RequestFactory, TestCase
from django.contrib.auth import get_user_model
from unittest.mock import patch, MagicMock

from gvsigol_services.download_api import (
    _is_vector_layer,
    _is_raster_layer,
    _apply_search_and_facets,
    DownloadLayersView,
    DownloadClipLayersView,
)
from gvsigol_services.models import Layer, DownloadClipLayer


class DownloadApiHelpersTest(SimpleTestCase):
    def test_is_vector_layer(self):
        layer = MagicMock(type='v_PostGIS')
        self.assertTrue(_is_vector_layer(layer))
        layer.type = 'c_GeoTIFF'
        self.assertFalse(_is_vector_layer(layer))

    def test_is_raster_layer(self):
        layer = MagicMock(type='c_GeoTIFF')
        self.assertTrue(_is_raster_layer(layer))
        layer.type = 'v_PostGIS'
        self.assertFalse(_is_raster_layer(layer))

    def test_apply_search_filters_q(self):
        qs = MagicMock()
        qs.filter.return_value = qs
        qs.distinct.return_value = qs
        result = _apply_search_and_facets(qs, {'q': 'costa'})
        qs.filter.assert_called()
        self.assertEqual(result, qs)


class DownloadLayersApiTest(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        User = get_user_model()
        self.user = User.objects.create_user(username='dl_user', password='x')

    @patch('gvsigol_services.download_api._downloadable_queryset')
    def test_layers_endpoint_returns_results(self, mock_qs):
        empty = Layer.objects.none()
        mock_qs.return_value = empty
        request = self.factory.get('/gvsigonline/services/api/v1/download/layers/')
        request.user = self.user
        response = DownloadLayersView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        self.assertIn('results', response.data)

    @patch('gvsigol_services.download_api._downloadable_queryset')
    def test_layers_group_by_project(self, mock_qs):
        empty = Layer.objects.none()
        mock_qs.return_value = empty
        request = self.factory.get(
            '/gvsigonline/services/api/v1/download/layers/',
            {'group_by': 'project'},
        )
        request.user = self.user
        response = DownloadLayersView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data.get('group_by'), 'project')
        self.assertIn('groups', response.data)

    @patch('gvsigol_services.download_api.get_layerread_by_user')
    def test_clip_layers_endpoint(self, mock_readable):
        mock_readable.return_value = Layer.objects.none()
        request = self.factory.get('/gvsigonline/services/api/v1/download/clip-layers/')
        request.user = self.user
        response = DownloadClipLayersView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data.get('count'), 0)
        self.assertEqual(response.data.get('results'), [])


class DownloadClipLayerModelTest(TestCase):
    def test_model_str_without_layer(self):
        entry = DownloadClipLayer(label='UF', order=1, active=True)
        self.assertEqual(str(entry), 'UF')


class SaveLayerClipConfigTest(SimpleTestCase):
    def _post(self, **values):
        from django.http import QueryDict
        post = QueryDict(mutable=True)
        for key, value in values.items():
            if isinstance(value, list):
                post.setlist(key, value)
            else:
                post[key] = value
        return post

    @patch('gvsigol_services.download_clip.DownloadClipLayer')
    def test_unchecked_removes_entry(self, model):
        from gvsigol_services.download_clip import save_layer_clip_config
        entry = MagicMock()
        model.objects.filter.return_value.first.return_value = entry
        self.assertTrue(save_layer_clip_config(MagicMock(), self._post(), True, True))
        entry.delete.assert_called_once()

    @patch('gvsigol_services.download_clip.DownloadClipLayer')
    def test_locked_form_keeps_entry_inactive(self, model):
        from gvsigol_services.download_clip import save_layer_clip_config
        entry = MagicMock(active=True)
        model.objects.filter.return_value.first.return_value = entry
        post = self._post(download_clip_keep='1')
        self.assertTrue(save_layer_clip_config(MagicMock(), post, False, True))
        entry.delete.assert_not_called()
        self.assertFalse(entry.active)
        entry.save.assert_called_once_with(update_fields=['active'])

    @patch('gvsigol_services.download_clip.layer_has_polygon_geometry', return_value=False)
    @patch('gvsigol_services.download_clip.DownloadClipLayer')
    def test_non_polygon_is_rejected_and_kept(self, model, _poly):
        from gvsigol_services.download_clip import save_layer_clip_config
        entry = MagicMock()
        model.objects.filter.return_value.first.return_value = entry
        post = self._post(download_clip_enabled='on')
        self.assertFalse(save_layer_clip_config(MagicMock(), post, True, True))
        entry.delete.assert_not_called()
        entry.save.assert_not_called()

    @patch('gvsigol_services.download_clip.layer_has_polygon_geometry', return_value=True)
    @patch('gvsigol_services.download_clip.DownloadClipLayer')
    def test_private_layer_is_saved_inactive(self, model, _poly):
        from gvsigol_services.download_clip import save_layer_clip_config
        model.objects.filter.return_value.first.return_value = None
        layer = MagicMock(title='Municipios')
        post = self._post(
            download_clip_enabled='on',
            download_clip_order='5',
            download_clip_filter_fields=['uf', 'nome', 'uf'],
        )
        self.assertTrue(save_layer_clip_config(layer, post, True, False))
        model.objects.create.assert_called_once_with(
            layer=layer, label='Municipios', order=5,
            filter_fields=['uf', 'nome'], active=False,
        )
