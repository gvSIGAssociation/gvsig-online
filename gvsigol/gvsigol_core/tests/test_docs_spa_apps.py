import os
import tempfile
from unittest import mock

from django.test import SimpleTestCase

from gvsigol_core import docs_center as dc


class DocsSpaAppsTests(SimpleTestCase):
    """Manuales de apps de la SPA sin paquete Django (app: spa_<nombre>, lista «spa_apps» del docs.yml)."""

    def parse(self, text):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, dc.MANIFEST_NAME), 'w', encoding='utf-8') as f:
                f.write(text)
            return dc._parse_spa_apps(root)

    def test_lista(self):
        self.assertEqual(self.parse('spa_apps: [download, "@scolab/otra"]\n'), ['download', 'otra'])

    def test_sin_lista(self):
        self.assertEqual(self.parse('manuals: []\n'), [])

    def test_nombre_no_valido(self):
        with self.assertLogs('gvsigol', level='WARNING'):
            self.assertEqual(self.parse('spa_apps: ["../x", download]\n'), ['download'])

    def test_app_enabled(self):
        with mock.patch.object(dc, 'spa_apps', return_value={'download'}):
            self.assertTrue(dc.app_enabled('spa_download'))
            self.assertFalse(dc.app_enabled('spa_otra'))
        self.assertTrue(dc.app_enabled('gvsigol_core'))
        self.assertFalse(dc.app_enabled('gvsigol_plugin_no_existe'))
