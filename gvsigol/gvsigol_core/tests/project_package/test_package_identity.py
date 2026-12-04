# -*- coding: utf-8 -*-
"""Identidad en destino: roles, bibliotecas, enumeraciones y ids del origen."""
import os
import shutil
import tempfile
from types import SimpleNamespace

from django.test import SimpleTestCase, override_settings

from gvsigol_core.project_package.identity import (
    apply_role_map,
    choose_library_name,
    collect_snapshot_roles,
    enumeration_items_signature,
    library_conflicts,
    rewrite_library_refs,
)


def _snapshot():
    return {
        'project_roles': [{'role': 'editores', 'permission': 'read'}, {'role': 'tecnicos', 'permission': 'read'}],
        'layer_groups': [{
            'layer_group': {'name': 'g', 'group_roles': [{'role': 'editores', 'permission': 'manage'}]},
            'layers': [{
                'export_id': 'a',
                'permissions': {
                    'read_roles': [{'role': 'editores', 'filtered': False, 'external': False},
                                   {'role': 'tecnicos', 'filtered': False, 'external': False}],
                    'write_roles': [{'role': 'editores', 'filtered': False, 'external': False}],
                    'manage_roles': [],
                },
                'datastore_roles': [{'role': 'tecnicos'}],
                'styles': [{'sld': '<ExternalGraphic><OnlineResource xlink:href="/media/symbol_libraries/Mis iconos/pin.svg"/>'
                                   '<OnlineResource xlink:href="/media/symbol_libraries/Mis%20iconos/b.svg"/>'}],
            }],
        }],
    }


class RoleMapTests(SimpleTestCase):
    def test_collect(self):
        self.assertEqual(collect_snapshot_roles(_snapshot()), ['editores', 'tecnicos'])

    def test_identity_when_no_map(self):
        snap = _snapshot()
        apply_role_map(snap, True, {})
        self.assertEqual(collect_snapshot_roles(snap), ['editores', 'tecnicos'])

    def test_map_discard_and_dedupe(self):
        snap = _snapshot()
        stats = apply_role_map(snap, True, {'tecnicos': 'editores_gva', 'editores': ''})
        self.assertEqual(collect_snapshot_roles(snap), ['editores_gva'])
        self.assertEqual(snap['project_roles'], [{'role': 'editores_gva', 'permission': 'read'}])
        self.assertGreater(stats['discarded'], 0)
        # Dos roles del origen asignados al mismo del destino no duplican filas.
        snap = _snapshot()
        apply_role_map(snap, True, {'tecnicos': 'editores'})
        reads = snap['layer_groups'][0]['layers'][0]['permissions']['read_roles']
        self.assertEqual(len(reads), 1)

    def test_no_permissions(self):
        snap = _snapshot()
        apply_role_map(snap, False, {})
        self.assertEqual(collect_snapshot_roles(snap), [])
        self.assertEqual(snap['project_roles'], [])


class LibraryTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.pkg = os.path.join(self.tmp, 'pkg')
        self.media = os.path.join(self.tmp, 'media', 'symbol_libraries')
        os.makedirs(self.pkg)
        os.makedirs(self.media)
        self.files = {}
        for name, data in (('pin.svg', b'<svg>A</svg>'), ('b.svg', b'<svg>B</svg>')):
            path = os.path.join(self.pkg, name)
            with open(path, 'wb') as fh:
                fh.write(data)
            self.files[name] = path

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _dest(self, lib, name, data):
        os.makedirs(os.path.join(self.media, lib), exist_ok=True)
        with open(os.path.join(self.media, lib, name), 'wb') as fh:
            fh.write(data)

    def test_new_library_keeps_name(self):
        self.assertEqual(choose_library_name('Iconos', self.media, self.files, lambda n: False), ('Iconos', []))

    def test_identical_icons_reuse(self):
        self._dest('Iconos', 'pin.svg', b'<svg>A</svg>')
        self.assertEqual(choose_library_name('Iconos', self.media, self.files, lambda n: True), ('Iconos', []))

    def test_conflict_renames(self):
        self._dest('Iconos', 'pin.svg', b'<svg>OTRO</svg>')
        self.assertEqual(library_conflicts(os.path.join(self.media, 'Iconos'), self.files), ['pin.svg'])
        name, conflicts = choose_library_name('Iconos', self.media, self.files, lambda n: n == 'Iconos')
        self.assertEqual((name, conflicts), ('Iconos_2', ['pin.svg']))
        # Iconos_2 ocupado en BD sin carpeta: se salta a Iconos_3.
        name, _ = choose_library_name('Iconos', self.media, self.files, lambda n: n in ('Iconos', 'Iconos_2'))
        self.assertEqual(name, 'Iconos_3')

    def test_rewrite_refs(self):
        snap = _snapshot()
        self.assertEqual(rewrite_library_refs(snap, 'Mis iconos', 'Mis iconos_2'), 1)
        sld = snap['layer_groups'][0]['layers'][0]['styles'][0]['sld']
        self.assertIn('symbol_libraries/Mis iconos_2/pin.svg', sld)
        self.assertIn('symbol_libraries/Mis%20iconos_2/b.svg', sld)


class EnumerationSignatureTests(SimpleTestCase):
    def test_signature(self):
        a = [{'name': 'Sí', 'order': 1, 'selected': False}, {'name': 'No', 'order': 2}]
        b = [{'name': 'No', 'order': 2, 'selected': False}, {'name': 'Sí', 'order': 1}]
        self.assertEqual(enumeration_items_signature(a), enumeration_items_signature(b))
        self.assertNotEqual(enumeration_items_signature(a), enumeration_items_signature(a[:1]))


class SourceIdTests(SimpleTestCase):
    def test_connection_key_has_no_id_fallback(self):
        from gvsigol_core.project_package.import_service import _connection_for_import_key

        with self.assertRaises(ValueError):
            _connection_for_import_key('conn_1', {})

    def test_autofill_only_same_server(self):
        from gvsigol_core.project_package.import_service import _autofill_foreign_connection_map

        snap = {'layer_groups': [{'layers': [{
            'source_layer_id': 1, 'layer': {'name': 'x', 'datastore_connection_key': 'conn_1'},
        }]}]}
        self.assertEqual(_autofill_foreign_connection_map(snap, {'a': 2}, same_server=False), {'a': 2})

    @override_settings(BASE_URL='https://gvsig.example.com/')
    def test_same_server(self):
        from gvsigol_core.project_package.import_service import _package_from_this_server

        job = SimpleNamespace(manifest_json={'source_base_url': 'https://gvsig.example.com'})
        self.assertTrue(_package_from_this_server(job))
        job = SimpleNamespace(manifest_json={'source_base_url': 'https://otro.example.com'})
        self.assertFalse(_package_from_this_server(job))
        self.assertFalse(_package_from_this_server(SimpleNamespace(manifest_json={})))
