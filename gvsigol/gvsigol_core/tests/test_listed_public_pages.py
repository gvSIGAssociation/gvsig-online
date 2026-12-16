# -*- coding: utf-8 -*-
"""«Mostrar en las páginas públicas» (Project.listed / Application.listed).

Un proyecto o aplicación público con listed=False sigue abierto por su enlace,
pero no aparece en la portada pública ni en el catálogo de capas públicas.
"""
from django.contrib.auth.models import User
from django.http import QueryDict
from django.template.loader import get_template
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from gvsigol_core import utils
from gvsigol_core.models import Application, Project, ProjectLayerGroup
from gvsigol_services.models import Layer, LayerGroup, Server


@override_settings(UI_HIDEN_PROJECTS_PREFIX='')
class ListedPublicPagesTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        def project(name, **kwargs):
            return Project.objects.create(name=name, title=name, center_lat='0', center_lon='0',
                                          extent='0,0,1,1', created_by='admin', **kwargs)

        cls.shown = project('lst_shown', is_public=True)
        cls.unlisted = project('lst_unlisted', is_public=True, listed=False)
        cls.private = project('lst_private', is_public=False)
        cls.app_shown = Application.objects.create(name='lst_app_shown', title='lst_app_shown',
                                                   description='', url='https://lst.invalid/', is_public=True,
                                                   created_by='admin')
        cls.app_unlisted = Application.objects.create(name='lst_app_unlisted', title='lst_app_unlisted',
                                                      description='', url='https://lst.invalid/', is_public=True,
                                                      listed=False, created_by='admin')

        server = Server.objects.create(name='lst_server', title='lst', description='',
                                       frontend_url='http://lst.invalid/geoserver', user='svc', password='p',
                                       default=False)
        cls.group_shown = LayerGroup.objects.create(name='lst_g1', title='G1', server_id=server.pk,
                                                    created_by='admin')
        cls.group_unlisted = LayerGroup.objects.create(name='lst_g2', title='G2', server_id=server.pk,
                                                       created_by='admin')
        ProjectLayerGroup.objects.create(project=cls.shown, layer_group=cls.group_shown)
        ProjectLayerGroup.objects.create(project=cls.unlisted, layer_group=cls.group_shown)
        ProjectLayerGroup.objects.create(project=cls.unlisted, layer_group=cls.group_unlisted)
        cls.layer_shown = Layer.objects.create(layer_group=cls.group_shown, name='lst_l1', title='L1',
                                               type='WMS', external=True, external_params='{}',
                                               public=True, created_by='admin')
        cls.layer_unlisted = Layer.objects.create(layer_group=cls.group_unlisted, name='lst_l2', title='L2',
                                                  type='WMS', external=True, external_params='{}',
                                                  public=True, created_by='admin')

    def test_por_defecto_se_muestra(self):
        self.assertTrue(Project.objects.get(pk=self.shown.pk).listed)
        self.assertTrue(Application.objects.get(pk=self.app_shown.pk).listed)

    def test_portada_publica(self):
        keys = {(item['item_type'], item['id']) for item in utils.get_public_items_ordered()}
        self.assertIn(('public', self.shown.id), keys)
        self.assertNotIn(('public', self.unlisted.id), keys)
        self.assertNotIn(('public', self.private.id), keys)
        self.assertIn(('app', self.app_shown.id), keys)
        self.assertNotIn(('app', self.app_unlisted.id), keys)

    def test_catalogo_de_capas(self):
        catalog = {item['id']: item for item in utils.get_public_layer_catalog()}
        # La capa del grupo compartido solo cita el visor que se muestra
        self.assertIn(self.layer_shown.id, catalog)
        self.assertEqual([v['id'] for v in catalog[self.layer_shown.id]['viewers']], [self.shown.id])
        # La capa que solo está en el proyecto oculto no aparece
        self.assertNotIn(self.layer_unlisted.id, catalog)



class ListedFromPostTests(SimpleTestCase):

    def test_publico_con_interruptor(self):
        self.assertTrue(utils.listed_from_post(QueryDict('listed_present=1&listed=on'), True, False))
        self.assertFalse(utils.listed_from_post(QueryDict('listed_present=1'), True, True))

    def test_no_publico_conserva_el_valor(self):
        # El interruptor va deshabilitado y no se envía
        self.assertFalse(utils.listed_from_post(QueryDict('listed_present=1'), False, False))
        self.assertTrue(utils.listed_from_post(QueryDict('listed_present=1'), False, True))
        self.assertTrue(utils.listed_from_post(QueryDict('listed_present=1'), False))

    def test_formulario_sin_interruptor_conserva_el_valor(self):
        # Usuario sin pestaña de permisos
        self.assertFalse(utils.listed_from_post(QueryDict(''), True, False))
        self.assertTrue(utils.listed_from_post(QueryDict(''), True))

    def test_plantillas_compilan(self):
        for name in ('project_add.html', 'project_update.html', 'application_add.html',
                     'application_update.html', 'project_list.html', 'application_list.html'):
            get_template(name)


class ListedAdminPagesTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser('lst_admin', 'lst@example.invalid', 'x')
        cls.project = Project.objects.create(name='lst_form', title='lst_form', center_lat='0', center_lon='0',
                                             extent='0,0,1,1', created_by='lst_admin', is_public=True,
                                             listed=False)
        cls.app = Application.objects.create(name='lst_form_app', title='lst_form_app', description='',
                                             url='https://lst.invalid/', is_public=True, listed=False,
                                             created_by='lst_admin')

    def setUp(self):
        self.client.force_login(self.admin)

    def test_formularios_de_alta(self):
        for name in ('project_add', 'application_add'):
            html = self.client.get(reverse(name)).content.decode()
            self.assertRegex(html, r'name="listed" id="listed" checked')
            self.assertIn('name="listed_present"', html)

    def test_formularios_de_edicion(self):
        html = self.client.get(reverse('project_update', args=[self.project.pk])).content.decode()
        self.assertIn('data-testid="core-project-listed"', html)
        self.assertNotRegex(html, r'name="listed" id="listed" checked')
        html = self.client.get(reverse('application_update', args=[self.app.pk])).content.decode()
        self.assertIn('data-testid="core-application-listed"', html)
        self.assertNotRegex(html, r'name="listed" id="listed" checked')

    def test_listados(self):
        html = self.client.get(reverse('application_list')).content.decode()
        self.assertIn('data-testid="core-application-unlisted"', html)
        html = self.client.get(reverse('project_list') + '?search=lst_form').content.decode()
        self.assertIn('data-testid="core-project-unlisted"', html)


@override_settings(UI_HIDEN_PROJECTS_PREFIX='')
class ListedProjectPackageTests(TestCase):
    """Paquetes de proyecto: se exporta e importa listed; los antiguos entran como visibles."""

    @classmethod
    def setUpTestData(cls):
        cls.project = Project.objects.create(name='lst_pkg', title='lst_pkg', center_lat='0', center_lon='0',
                                             extent='0,0,1,1', created_by='admin', is_public=True,
                                             listed=False)

    def test_exportacion_y_huella(self):
        from gvsigol_core.project_package.export_service import _project_scalar
        from gvsigol_core.project_package.fingerprint import project_fingerprint
        self.assertIs(_project_scalar(self.project)['listed'], False)
        self.assertIs(project_fingerprint(self.project, with_counts=False)['project']['listed'], False)

    def test_resumen_previo(self):
        from django.template.loader import render_to_string
        base = {'name': 'p', 'renamed': False, 'wanted_name': 'p', 'title': 'P'}
        preview = {'project': dict(base, public=True, listed=False), 'groups': [], 'counts': {},
                   'libraries': [], 'permissions': {}, 'plugins': [], 'extras': {}, 'attention': [],
                   'previous_imports': []}
        html = render_to_string('project_package_import_preview.html', {'preview': preview})
        self.assertIn('data-testid="core-package-unlisted"', html)
        preview['project'] = dict(base, public=True, listed=True)
        html = render_to_string('project_package_import_preview.html', {'preview': preview})
        self.assertNotIn('core-package-unlisted', html)
