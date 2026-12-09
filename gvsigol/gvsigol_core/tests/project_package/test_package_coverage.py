# -*- coding: utf-8 -*-
"""F5: cobertura del core (bibliotecas completas, extras de capa/proyecto, vistas compartidas)."""
import json
import os
import shutil
import tempfile
import zipfile

from django.test import SimpleTestCase

from gvsigol_core.project_package.extras import _clean_topology, remap_shared_view_state
from gvsigol_core.project_package.identity import library_conflicts, same_icon

SVG = (b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
       b'<script>alert(1)</script><circle cx="5" cy="5" r="4" fill="red"/></svg>')


class SharedViewStateTests(SimpleTestCase):
    def test_remap_ids(self):
        state = json.dumps({
            'layers': {'layer-10': {'id': 'layer-10', 'visible': True},
                       'layer-11': {'visible': False},
                       'layer-99': {'visible': True},
                       'otra': {'visible': True}},
            'checkedLayers': ['layer-10', 'layer-99', 'grupo-1'],
            'baseLayerId': 'layer-11', 'baseLayerOpacity': 0.5,
            'map': {'zoom': 7},
        })
        data = json.loads(remap_shared_view_state(state, {10: 210, 11: 211}))
        self.assertEqual(set(data['layers']), {'layer-210', 'layer-211', 'otra'})
        self.assertEqual(data['layers']['layer-210']['id'], 'layer-210')
        self.assertEqual(data['checkedLayers'], ['layer-210', 'grupo-1'])
        self.assertEqual((data['baseLayerId'], data['baseLayerOpacity']), ('layer-211', 0.5))
        self.assertEqual(data['map'], {'zoom': 7})

    def test_unknown_base_and_bad_json(self):
        data = json.loads(remap_shared_view_state(
            json.dumps({'baseLayerId': 'layer-5', 'baseLayerOpacity': 1}), {}))
        self.assertIsNone(data['baseLayerId'])
        self.assertNotIn('baseLayerOpacity', data)
        self.assertEqual(remap_shared_view_state('no json', {1: 2}), 'no json')
        self.assertEqual(remap_shared_view_state('', {1: 2}), '')


class TopologyTests(SimpleTestCase):
    def _res(self, schema, table):
        return {('ds_x', 'zonas'): ('ds_y', 'zonas_1')}.get((schema, table))

    def test_remap_and_reject_sql(self):
        fields = _clean_topology({
            'no_overlap': True,
            'must_be_covered_by': True, 'covered_by_layer': 'ds_x.zonas',
            'must_not_overlap_with': True,
            'overlap_layers': ['ds_x.zonas', 'otra.t', 'x.t; drop table y', 5],
            'contiguous_tolerance': 2, 'no_gaps': 'yes',
        }, self._res)
        self.assertEqual(fields['covered_by_layer'], 'ds_y.zonas_1')
        self.assertEqual(fields['overlap_layers'], ['ds_y.zonas_1', 'otra.t'])
        self.assertEqual(fields['contiguous_tolerance'], 2.0)
        self.assertNotIn('no_gaps', fields)
        self.assertTrue(fields['must_be_covered_by'])

    def test_invalid_reference_disables_rule(self):
        fields = _clean_topology({
            'must_be_covered_by': True, 'covered_by_layer': 'a.b) t; select 1 --',
            'must_not_overlap_with': True, 'overlap_layers': ['nada'],
        }, None)
        self.assertIsNone(fields['covered_by_layer'])
        self.assertFalse(fields['must_be_covered_by'])
        self.assertFalse(fields['must_not_overlap_with'])


class LibraryIconTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, rel, data):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(data)
        return path

    def test_sanitized_svg_is_same_icon(self):
        from gvsigol_symbology.external_graphics import sanitize_svg

        src = self._write('pkg/a.svg', SVG)
        clean = sanitize_svg(SVG)
        dest = self._write('dest/a.svg', clean if isinstance(clean, bytes) else clean.encode('utf-8'))
        self.assertTrue(same_icon(dest, src))
        other = self._write('dest/b.svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>')
        self.assertFalse(same_icon(other, src))
        self.assertEqual(library_conflicts(os.path.join(self.tmp, 'dest'), {'a.svg': src}), [])

    def test_png_compared_by_hash(self):
        src = self._write('pkg/a.png', b'\x89PNG1')
        dest = self._write('dest/a.png', b'\x89PNG2')
        self.assertFalse(same_icon(dest, src))

    def test_invalid_library_package_falls_back(self):
        from gvsigol_core.project_package import import_service as svc

        zpath = os.path.join(self.tmp, 'symbology', 'library_packages', 'lib.zip')
        os.makedirs(os.path.dirname(zpath))
        with zipfile.ZipFile(zpath, 'w') as zf:
            zf.writestr('../fuera.txt', 'x')
        report = []
        self.assertEqual(svc._unpack_library_package(self.tmp, 'lib', report), (None, {}))
        self.assertIn('symbol_library_package_invalid', report[0])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'symbology', 'fuera.txt')))

    def test_library_package_resources(self):
        from gvsigol_core.project_package import import_service as svc

        zpath = os.path.join(self.tmp, 'symbology', 'library_packages', 'lib.zip')
        os.makedirs(os.path.dirname(zpath))
        with zipfile.ZipFile(zpath, 'w') as zf:
            zf.writestr('symbol-a-0.sld', '<x/>')
            zf.writestr('resources/icono.svg', SVG)
        zip_path, res = svc._unpack_library_package(self.tmp, 'lib', [])
        self.assertEqual(zip_path, zpath)
        self.assertEqual(sorted(res), ['icono.svg'])
