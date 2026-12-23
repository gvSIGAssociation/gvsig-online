# -*- coding: utf-8 -*-
from io import BytesIO
from unittest import mock

from PIL import Image
from django.conf import settings
from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import RequestFactory, SimpleTestCase, TestCase
from gvsigol_plugin_panels.utils import (
    unique_slug, normalize_rows, apply_widget_payload, serialize_panel,
    is_vector_layer,
)
from gvsigol_core.models import Project
from gvsigol_plugin_panels import views
from gvsigol_plugin_panels.models import Panel, PanelDataset, PanelWidget
from gvsigol_plugin_panels.views import _reassignable_roles, _uploaded_panel_image


class FakeQuerySet:
    def __init__(self, slugs):
        self.slugs = set(slugs)

    def exclude(self, pk=None):
        return self

    def filter(self, slug=None):
        class R:
            def __init__(self, exists):
                self._exists = exists

            def exists(self):
                return self._exists
        return R(slug in self.slugs)


class FakeManager:
    def __init__(self, slugs):
        self._qs = FakeQuerySet(slugs)

    def all(self):
        return self._qs

    def filter(self, slug=None):
        return self._qs.filter(slug=slug)

    def exclude(self, pk=None):
        return self._qs.exclude(pk=pk)


class UtilsTests(SimpleTestCase):
    def test_unique_slug_increments(self):
        with mock.patch.object(Panel, 'objects', FakeManager({'informe', 'informe-2'})):
            self.assertEqual(unique_slug('Informe'), 'informe-3')

    def test_normalize_rows_limit_and_keys(self):
        rows = [{'A': 1}, 'skip', {None: 2, 'b': 3}]
        out = normalize_rows(rows, limit=10)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]['A'], 1)
        self.assertIn('b', out[1])

    def test_apply_widget_payload_defaults(self):
        widget = PanelWidget(widget_type='bar', filter_mode='linked')
        apply_widget_payload(widget, {
            'widget_type': 'not-a-type',
            'title': 'KPI',
            'filter_mode': 'independent',
            'x': 2,
            'dataset_id': '',
        }, index=4)
        self.assertEqual(widget.widget_type, 'bar')
        self.assertEqual(widget.title, 'KPI')
        self.assertEqual(widget.filter_mode, 'independent')
        self.assertEqual(widget.x, 2)
        self.assertIsNone(widget.dataset_id)
        self.assertEqual(widget.sort_order, 4)

    def test_raster_layers_are_not_vector(self):
        raster = mock.Mock(type='c_GeoTIFF')
        raster.datastore.type = 'c_GeoTIFF'
        vector = mock.Mock(type='v_PostGIS')
        vector.datastore.type = 'v_PostGIS'
        shapefile = mock.Mock(type='')
        shapefile.datastore.type = 'v_SHP'
        self.assertFalse(is_vector_layer(raster))
        self.assertTrue(is_vector_layer(vector))
        self.assertTrue(is_vector_layer(shapefile))

    def test_panel_image_falls_back_to_default(self):
        panel = Panel(title='Panel', slug='panel')
        self.assertTrue(panel.image_url.endswith('/panels/panel.svg'))

    def test_uploaded_panel_image_is_validated(self):
        content = BytesIO()
        Image.new('RGB', (2, 2), '#26648c').save(content, format='PNG')
        request = RequestFactory().post('/', {
            'panel-image': SimpleUploadedFile(
                'panel.png', content.getvalue(), content_type='image/png'),
        })
        image = _uploaded_panel_image(request)
        self.assertEqual(image.name, 'panel.png')

    def test_invalid_panel_image_is_rejected(self):
        request = RequestFactory().post('/', {
            'panel-image': SimpleUploadedFile(
                'panel.png', b'not an image', content_type='image/png'),
        })
        with self.assertRaises(ValidationError):
            _uploaded_panel_image(request)


class FakeRoleQuerySet:
    def __init__(self, roles):
        self.roles = roles

    def values_list(self, field, flat=False):
        return list(self.roles)


class PublishLayersTests(SimpleTestCase):
    def test_reassignable_roles_drops_duplicates_and_admin(self):
        roles = FakeRoleQuerySet(
            ['GVSIGOL_DJANGO_SUPERUSER', 'tecnicos', 'tecnicos', 'consulta'])
        self.assertEqual(
            _reassignable_roles(roles, ('GVSIGOL_DJANGO_SUPERUSER',)),
            ['tecnicos', 'consulta'])

    def test_reassignable_roles_keeps_admin_when_not_skipped(self):
        roles = FakeRoleQuerySet(['GVSIGOL_DJANGO_SUPERUSER'])
        self.assertEqual(
            _reassignable_roles(roles), ['GVSIGOL_DJANGO_SUPERUSER'])


class StandalonePanelTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.owner = User.objects.create_user(username='panel-owner')

    def request_for(self, user):
        request = self.factory.get('/')
        request.user = user
        return request

    def test_standalone_owner_can_manage_private_panel(self):
        panel = Panel.objects.create(
            title='Autonomous', slug='autonomous', created_by=self.owner.username)
        self.assertTrue(panel.can_read(self.request_for(self.owner)))
        self.assertTrue(panel.can_manage(self.request_for(self.owner)))
        self.assertFalse(panel.can_read(self.request_for(AnonymousUser())))

    def test_public_standalone_panel_is_anonymous_readable(self):
        panel = Panel.objects.create(
            title='Public', slug='public-panel', is_public=True)
        self.assertTrue(panel.can_read(self.request_for(AnonymousUser())))

    def test_standalone_paths_do_not_contain_project(self):
        panel = Panel.objects.create(title='Global', slug='global-panel')
        data = serialize_panel(panel, include_widgets=False)
        self.assertEqual(data['public_path'], '/panel/global-panel/')
        self.assertEqual(data['edit_path'], '/panel/global-panel/edit/')
        self.assertEqual(data['relative_image'], panel.image_url)
        self.assertEqual(data['image'], settings.BASE_URL + panel.image_url)
        self.assertTrue(data['image'].startswith(('http://', 'https://')))

    def test_standalone_slug_is_unique(self):
        Panel.objects.create(title='First', slug='same')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Panel.objects.create(title='Second', slug='same')


def _project(name, **kwargs):
    return Project.objects.create(
        name=name, title=name, center_lat='0', center_lon='0', extent='0,0,0,0',
        created_by=kwargs.pop('created_by', 'admin'), **kwargs)


class DatasetAccessTests(TestCase):
    """GET panels/datasets/<id>/: las filas se leen a través de un cuadro de mando."""

    def setUp(self):
        self.factory = RequestFactory()
        self.owner = User.objects.create_user(username='dataset-owner')

    def get(self, dataset, user):
        request = self.factory.get('/')
        request.user = user
        return views.dataset_detail(request, dataset.id)

    def test_public_project_does_not_expose_rows_of_restricted_panel(self):
        project = _project('public-project', is_public=True)
        panel = Panel.objects.create(
            project=project, title='Restricted', slug='restricted-ds',
            created_by=self.owner.username)
        dataset = PanelDataset.objects.create(
            project=project, name='rows', source_type=PanelDataset.SOURCE_SHEET,
            rows=[{'a': 1}])
        PanelWidget.objects.create(panel=panel, widget_type='table', dataset=dataset)
        self.assertEqual(self.get(dataset, AnonymousUser()).status_code, 403)
        self.assertEqual(self.get(dataset, self.owner).status_code, 200)

    def test_rows_readable_through_a_public_panel_widget(self):
        project = _project('private-project')
        panel = Panel.objects.create(
            project=project, title='Public', slug='public-ds', is_public=True)
        dataset = PanelDataset.objects.create(
            project=project, name='rows', source_type=PanelDataset.SOURCE_SHEET)
        PanelWidget.objects.create(panel=panel, widget_type='table', dataset=dataset)
        self.assertEqual(self.get(dataset, AnonymousUser()).status_code, 200)

    def test_panel_scoped_dataset_follows_its_panel(self):
        panel = Panel.objects.create(
            title='Own', slug='own-ds', created_by=self.owner.username)
        dataset = PanelDataset.objects.create(
            panel=panel, name='rows', source_type=PanelDataset.SOURCE_SHEET)
        self.assertEqual(self.get(dataset, AnonymousUser()).status_code, 403)
        self.assertEqual(self.get(dataset, self.owner).status_code, 200)

    def test_project_delete_keeps_widget_data(self):
        project = _project('doomed-project')
        panel = Panel.objects.create(project=project, title='Kept', slug='kept-ds')
        dataset = PanelDataset.objects.create(
            project=project, name='rows', source_type=PanelDataset.SOURCE_SHEET,
            rows=[{'a': 1}])
        widget = PanelWidget.objects.create(panel=panel, widget_type='table', dataset=dataset)
        project.delete()
        widget.refresh_from_db()
        panel.refresh_from_db()
        self.assertIsNone(panel.project_id)
        self.assertIsNotNone(widget.dataset_id)
        self.assertEqual(widget.dataset.panel_id, panel.id)
        self.assertEqual(widget.dataset.rows, [{'a': 1}])


class ProjectLayersAccessTests(SimpleTestCase):
    """panels/projects/<pid>/layers/ y .../fields/ respetan los permisos de cada capa."""

    def setUp(self):
        self.factory = RequestFactory()
        self.readable = mock.Mock(id=1)
        self.private = mock.Mock(id=2)

    def request(self):
        request = self.factory.get('/')
        request.user = mock.Mock(is_authenticated=True)
        return request

    def can_read(self, request, layer):
        return layer is self.readable

    def test_project_layers_filters_unreadable_layers(self):
        with mock.patch.object(views, '_get_project', return_value=mock.Mock()), \
                mock.patch.object(views, 'can_read_project', return_value=True), \
                mock.patch.object(views.utils, 'project_operational_layers',
                                  return_value=[self.readable, self.private]), \
                mock.patch.object(views.utils, 'serialize_layer', side_effect=lambda l: {'id': l.id}), \
                mock.patch.object(views.services_utils, 'can_read_layer', side_effect=self.can_read):
            response = views.project_layers(self.request(), 7)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'"layers": [{"id": 1}]', response.content)

    def test_layer_fields_forbidden_for_unreadable_layer(self):
        with mock.patch.object(views, '_get_project', return_value=mock.Mock()), \
                mock.patch.object(views, 'can_read_project', return_value=True), \
                mock.patch.object(views, 'get_object_or_404', return_value=self.private), \
                mock.patch.object(views.services_utils, 'can_read_layer', side_effect=self.can_read), \
                mock.patch.object(views.utils, 'load_layer_fields') as load_fields:
            response = views.layer_fields(self.request(), 7, 2)
        self.assertEqual(response.status_code, 403)
        load_fields.assert_not_called()


class AdminFormValidationTests(SimpleTestCase):
    """Longitudes máximas y formulario que conserva lo escrito."""

    def post(self, **data):
        request = RequestFactory().post('/', data)
        request.user = mock.Mock(is_authenticated=True, is_staff=True, is_superuser=False)
        return request

    def test_lengths_are_validated(self):
        request = self.post(name='n' * 151, title='t' * 151, description='d' * 501)
        name, title, description, image, errors = views._clean_panel_form(request)
        self.assertEqual(len(errors), 3)
        request = self.post(name='n' * 150, title='t' * 150, description='d' * 500)
        self.assertEqual(views._clean_panel_form(request)[4], [])

    def test_required_fields(self):
        errors = views._clean_panel_form(self.post(name='', title='T'))[4]
        self.assertEqual(len(errors), 1)

    def test_new_panel_form_is_rendered_again_with_posted_values(self):
        request = self.post(**{
            'name': 'n' * 151, 'title': 'Title', 'description': 'Text',
            'is_public': 'on', 'read-role-tecnicos': 'on', 'manage-role-jefes': 'on',
        })
        roles = [{'name': 'tecnicos'}, {'name': 'jefes'}, {'name': 'otros'}]
        with mock.patch.object(views, 'render') as render, \
                mock.patch.object(views, 'messages'), \
                mock.patch.object(views, '_manageable_projects', return_value=[]), \
                mock.patch.object(views.auth_backend, 'get_all_roles_details', return_value=roles), \
                mock.patch.object(views.Panel.objects, 'create') as create:
            views.dashboard_panel_add(request)
        create.assert_not_called()
        context = render.call_args[0][2]
        self.assertEqual(context['form']['name'], 'n' * 151)
        self.assertEqual(context['form']['title'], 'Title')
        self.assertEqual(context['form']['description'], 'Text')
        self.assertTrue(context['form']['is_public'])
        checked = {
            role['name']: (role['read_checked'], role['manage_checked'])
            for role in context['roles']
        }
        self.assertEqual(checked, {
            'tecnicos': (True, False), 'jefes': (False, True), 'otros': (False, False)})


class ProjectDatasetsAccessTests(SimpleTestCase):
    """GET panels/projects/<pid>/datasets/ exige gestionar el proyecto."""

    def get(self, user, can_manage):
        request = RequestFactory().get('/')
        request.user = user
        project = mock.Mock(is_public=True)
        project.can_manage.return_value = can_manage
        project.panel_datasets.all.return_value.order_by.return_value = []
        with mock.patch.object(views, '_get_project', return_value=project), \
                mock.patch.object(views, 'can_read_project', return_value=True):
            return views.project_datasets(request, 7)

    def test_anonymous_on_public_project_is_forbidden(self):
        self.assertEqual(self.get(AnonymousUser(), False).status_code, 403)

    def test_reader_is_forbidden(self):
        user = mock.Mock(is_authenticated=True, is_superuser=False)
        self.assertEqual(self.get(user, False).status_code, 403)

    def test_manager_lists_datasets(self):
        user = mock.Mock(is_authenticated=True, is_superuser=False)
        self.assertEqual(self.get(user, True).status_code, 200)

    def test_superuser_lists_datasets(self):
        user = mock.Mock(is_authenticated=True, is_superuser=True)
        self.assertEqual(self.get(user, False).status_code, 200)
