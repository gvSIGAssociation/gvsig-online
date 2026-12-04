# -*- coding: utf-8 -*-
"""F8: formato 1.1.0 (solo añade contenido), lista de contenido y avisos de paquetes antiguos."""
import json

from django.test import SimpleTestCase

from gvsigol_core.project_package.constants import PACKAGE_FEATURES, PACKAGE_FORMAT_VERSION
from gvsigol_core.project_package.manifest import (
    build_base_manifest,
    is_compatible_version,
    missing_features,
    package_features,
)
from gvsigol_core.project_package.scrub import plaintext_secret_layers


class FormatVersionTests(SimpleTestCase):
    def test_version_and_compatibility(self):
        self.assertEqual(PACKAGE_FORMAT_VERSION, '1.1.0')
        # Un lector 1.x acepta los paquetes nuevos y este acepta los 1.0.
        self.assertTrue(is_compatible_version('1.0.0'))
        self.assertTrue(is_compatible_version('1.1.0'))
        self.assertFalse(is_compatible_version('2.0.0'))

    def test_manifest_features(self):
        man = build_base_manifest('p', {}, [])
        self.assertEqual(man['package_format_version'], '1.1.0')
        self.assertEqual(package_features(man), set(PACKAGE_FEATURES))
        self.assertEqual(missing_features(man), [])
        self.assertEqual(missing_features({'package_format_version': '1.0.0'}), list(PACKAGE_FEATURES))


class PlaintextSecretsTests(SimpleTestCase):
    def _snap(self, ld):
        return {'layer_groups': [{'layers': [{'export_id': 'e', 'layer': ld}]}]}

    def test_detects_old_db_password(self):
        params = json.dumps({'host': 'db', 'user': 'u', 'passwd': 'secreta'})
        self.assertEqual(plaintext_secret_layers(self._snap({'title': 'Ríos', 'datastore_connection_params': params})),
                         ['Ríos'])

    def test_masked_or_empty_is_fine(self):
        for value in ('****', '', None):
            params = json.dumps({'passwd': value})
            self.assertEqual(plaintext_secret_layers(self._snap({'name': 'a', 'datastore_connection_params': params})), [])
        self.assertEqual(plaintext_secret_layers(self._snap({'name': 'a', 'external_params': '{"url": "x"}'})), [])


class OldPackageNoteTests(SimpleTestCase):
    def test_note(self):
        from gvsigol_core.project_package.preview import _old_package_note

        self.assertEqual(_old_package_note(build_base_manifest('p', {}, [])), '')
        note = _old_package_note({'package_format_version': '1.0.0'})
        self.assertIn('1.0.0', note)
