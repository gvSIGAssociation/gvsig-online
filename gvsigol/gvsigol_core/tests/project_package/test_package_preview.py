# -*- coding: utf-8 -*-
"""F7: vista previa de la importación (preview.py) y su plantilla."""
import datetime
from unittest import mock

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from gvsigol_core.project_package import hooks
from gvsigol_core.project_package import preview as pv


def _entry(eid, layer_type='v_PostGIS', **kw):
    ld = kw.pop('layer', {})
    ld.setdefault('name', eid)
    entry = {'export_id': eid, 'layer_type': layer_type, 'layer': ld}
    entry.update(kw)
    return entry


class LayerDecisionTests(SimpleTestCase):
    def setUp(self):
        self._saved = hooks._cache
        hooks._cache = {}
        self.ctx = hooks.ImportContext(None, None, 'u', [])

    def tearDown(self):
        hooks._cache = self._saved

    def decide(self, entry, wiz=None):
        return pv._layer_in_new_group(entry, pv._Skips(wiz or {}, {}), self.ctx)[0]

    def test_model_public_table(self):
        e = _entry('m', layer={'schema_name': 'public'})
        self.assertEqual(self.decide(e), pv.REUSE)
        self.assertEqual(self.decide(e, {'truncate_model_layer_export_ids': ['m']}), pv.CREATE)
        self.assertEqual(self.decide(e, {'skip_model_public_export_ids': ['m']}), pv.SKIP)

    def test_vector_with_data(self):
        e = _entry('a', vector_gpkg='vectors/a.gpkg', layer={'schema_name': 'ds_x'})
        self.assertEqual(self.decide(e), pv.CREATE)
        self.assertEqual(self.decide(e, {'skip_gpkg_layer_export_ids': ['a']}), pv.SKIP)
        self.assertEqual(self.decide(e, {'skip_gpkg_connection_keys': ['local_cartodb']}), pv.SKIP)

    def test_external_raster_and_unknown(self):
        ext = _entry('x', 'e_WMS', layer={'external': True})
        self.assertEqual(self.decide(ext), pv.CREATE)
        self.assertEqual(self.decide(ext, {'skip_external_export_ids': ['x']}), pv.SKIP)
        ras = _entry('r', 'c_GeoTIFF', raster_bundle={'primary': 'a.tif'})
        self.assertEqual(self.decide(ras, {'skip_raster_export_ids': ['r']}), pv.SKIP)
        self.assertEqual(self.decide(_entry('z', 'raro')), pv.SKIP)

    def test_plugin_layer_without_plugin(self):
        self.ctx._plugins = {'viewer3d': {'label': '3D', 'layer_types': ['3DTILES']}}
        action, note = pv._layer_in_new_group(_entry('t', '3DTILES', layer={'external': True}),
                                              pv._Skips({}, {}), self.ctx)
        self.assertEqual(action, pv.SKIP)
        self.assertIn('3D', note)


class PreviewTemplateTests(SimpleTestCase):
    def _preview(self, previous=()):
        return {
            'project': {'name': 'p_2', 'renamed': True, 'wanted_name': 'p', 'title': 'Proyecto', 'public': False},
            'groups': [{'title': 'G', 'action': 'create', 'note': '', 'baselayer': False, 'has_skips': True,
                        'layers': [{'title': 'Capa <b>', 'kind': 'Ráster', 'action': 'skip', 'note': 'motivo'}]}],
            'counts': {'create': 0, 'reuse': 0, 'skip': 1},
            'libraries': [{'name': 'l', 'final_name': 'l_2', 'action': 'create', 'note': 'n'}],
            'permissions': {'had': True, 'import': True, 'roles': ['a', 'b'], 'new_roles': ['b'],
                            'mapped': 1, 'discarded': 0},
            'plugins': [{'label': 'Visor 3D', 'installed': False}],
            'extras': {'shared_views': 2, 'markers': 0, 'favorite_filters': 0},
            'attention': ['revisar esto'],
            'on_layer_error': 'rollback',
            'previous_imports': list(previous),
        }

    def test_render(self):
        html = render_to_string('project_package_import_preview.html', {'preview': self._preview()})
        self.assertIn('Capa &lt;b&gt;', html)
        self.assertIn('revisar esto', html)
        self.assertNotIn('pp-confirm-duplicate', html)

    def test_duplicate_requires_checkbox(self):
        prev = {'job_id': 'j', 'created_at': datetime.datetime(2026, 12, 1, 10, 0), 'created_by': 'ana',
                'project_id': None, 'project_title': '', 'project_deleted': True}
        html = render_to_string('project_package_import_preview.html', {'preview': self._preview([prev])})
        self.assertIn('id="pp-confirm-duplicate"', html)
        self.assertIn('01/12/2026', html)


class PreviousImportsTests(SimpleTestCase):
    def test_without_inventory(self):
        job = mock.Mock(manifest_json={})
        self.assertEqual(pv.find_previous_imports(job), [])


class ReportRowsTests(SimpleTestCase):
    SUMMARY = {
        'errors': ['falló'],
        'skipped_layers': [
            {'layer': 'A', 'reason': 'x', 'reason_code': 'wizard_skip', 'message': ''},
            {'layer': 'B', 'reason': 'y', 'reason_code': 'plugin_missing', 'message': 'sin plugin', 'table': 't'},
        ],
        'warnings': ['aviso'],
        'imported_layers': [{'layer': '=C', 'kind': 'Vector', 'table': 'tabla_c'}],
        'reused_layers': [{'layer': 'D', 'connection': 'externa'}],
    }

    def test_order_and_attention(self):
        from gvsigol_core.project_package.report_summary import report_rows

        rows = report_rows(self.SUMMARY)
        self.assertEqual([r['status'] for r in rows], ['error', 'skipped', 'warning', 'skipped', 'created', 'reused'])
        self.assertEqual([r['item'] for r in rows if r['attention']], ['', 'B', ''])
        self.assertEqual(rows[1]['detail'], 'sin plugin (t)')

    def test_csv(self):
        import csv
        import io

        from gvsigol_core.project_package.report_summary import report_csv

        buf = io.StringIO()
        report_csv(self.SUMMARY, buf)
        text = buf.getvalue()
        self.assertTrue(text.startswith('﻿'))
        data = list(csv.reader(io.StringIO(text[1:]), delimiter=';'))
        self.assertEqual(len(data), 7)
        self.assertEqual(data[5][2], "'=C")


class WizardViewSourceTests(SimpleTestCase):
    def test_gettext_alias_not_shadowed(self):
        """Asignar «_» en la vista del asistente lo vuelve local y rompe sus mensajes de error."""
        import ast
        import inspect

        from gvsigol_core import views

        tree = ast.parse(inspect.getsource(views.project_package_import_wizard).lstrip())
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        self.assertNotIn('_', names)
