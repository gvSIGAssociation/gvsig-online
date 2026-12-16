# -*- coding: utf-8 -*-
"""Lista pública de proyectos (api/v1/public/projects/) y «Mostrar en las páginas públicas».

Los proyectos públicos con listed=False no salen, salvo con ?hidden=true (como el prefijo
UI_HIDEN_PROJECTS_PREFIX).
"""
from django.test import TestCase, override_settings
from django.urls import reverse

from gvsigol_core.models import Project


@override_settings(UI_HIDEN_PROJECTS_PREFIX='')
class PublicProjectListListedTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        def project(name, **kwargs):
            return Project.objects.create(name=name, title=name, center_lat='0', center_lon='0',
                                          extent='0,0,1,1', created_by='admin', is_public=True, **kwargs)
        cls.shown = project('papi_shown')
        cls.unlisted = project('papi_unlisted', listed=False)

    def ids(self, query=''):
        response = self.client.get(reverse('get_public_project_list') + query)
        self.assertEqual(response.status_code, 200)
        return {item['id'] for item in response.json()['content']}

    def test_oculto_fuera_de_la_lista(self):
        ids = self.ids()
        self.assertIn(self.shown.id, ids)
        self.assertNotIn(self.unlisted.id, ids)

    def test_hidden_true_lo_incluye(self):
        ids = self.ids('?hidden=true')
        self.assertIn(self.shown.id, ids)
        self.assertIn(self.unlisted.id, ids)
