# -*- coding: utf-8 -*-
"""F6: enganches de plugins (hooks.py) y lo que aporta cada plugin instalado."""
import types
import unittest

from django.apps import apps
from django.test import SimpleTestCase

from gvsigol_core.project_package import hooks
from gvsigol_core.project_package.ledger import ImportLedger


def _hook(key, **fns):
    mod = types.ModuleType('fake_%s' % key)
    mod.KEY = key
    mod.VERSION = 2
    mod.LABEL = key.upper()
    for name, fn in fns.items():
        setattr(mod, name, fn)
    if 'LAYER_TYPES' in fns:
        mod.LAYER_TYPES = fns['LAYER_TYPES']
    return hooks.PluginHook(mod)


class FakeLedger(ImportLedger):
    def __init__(self):
        super().__init__(server_id=None)
        self.undone = []

    def _undo_object(self, gs, model, pk, touched_groups=None):
        self.undone.append((model, pk))


class HooksTestBase(SimpleTestCase):
    def setUp(self):
        self._saved = hooks._cache

    def tearDown(self):
        hooks._cache = self._saved

    def use(self, *items):
        hooks._cache = {h.key: h for h in items}


class ExportHooksTests(HooksTestBase):
    def test_export_and_capabilities(self):
        self.use(
            _hook('a', export_layer=lambda layer, ctx: {'x': ctx.export_id(layer)},
                  export_project=lambda project, ctx: None),
            _hook('b', export_layer=lambda layer, ctx: None),
            _hook('c', export_layer=lambda layer, ctx: 1 / 0),
        )
        ctx = hooks.ExportContext('p', {7: 'e7'})
        self.assertEqual(hooks.export_layer(7, ctx), {'a': {'x': 'e7'}})
        self.assertEqual(hooks.export_project('p', ctx), {})
        self.assertEqual(ctx.capabilities(), {'a': {'version': 2, 'label': 'A', 'layer_types': []}})


class ImportHooksTests(HooksTestBase):
    def _ctx(self, report, manifest=None, **kw):
        return hooks.ImportContext('proj', None, 'u', report, manifest=manifest, **kw)

    def test_missing_plugins_and_blocker(self):
        self.use(_hook('a'))
        manifest = {'capabilities_required': {'plugins': {
            'a': {'version': 1}, 'v3d': {'label': '3D', 'layer_types': ['3DTILES']}}}}
        self.assertEqual(hooks.missing_plugins(manifest), [('v3d', '3D')])
        ctx = self._ctx([], manifest)
        self.assertIn('3D', hooks.layer_blocker({'layer_type': '3DTILES'}, ctx))
        self.assertIsNone(hooks.layer_blocker({'layer_type': 'v_PostGIS'}, ctx))

    def test_blocker_of_installed_plugin(self):
        self.use(_hook('v', LAYER_TYPES=('3DTILES',),
                       check_layer=lambda data, entry, ctx: None if data else 'sin datos'))
        ctx = self._ctx([])
        self.assertEqual(hooks.layer_blocker({'layer_type': '3DTILES'}, ctx), 'sin datos')
        self.assertIsNone(hooks.layer_blocker({'layer_type': '3DTILES', 'plugins': {'v': {'d': 1}}}, ctx))

    def test_project_hook_failure_rolls_back_only_its_objects(self):
        class Obj:
            def __init__(self, pk):
                self.pk = pk
                self._meta = types.SimpleNamespace(label='app.Model')

        def bad(data, project, ctx):
            ctx.created(Obj(2))
            raise ValueError('falla')

        self.use(_hook('ok', import_project=lambda d, p, ctx: ctx.created(Obj(1))),
                 _hook('bad', import_project=bad))
        report = []
        snapshot = {'plugins': {'ok': {}, 'bad': {}, 'gone': {}}}
        with FakeLedger() as ledger:
            hooks.import_all(snapshot, 'proj', self._ctx(report))
        self.assertEqual(ledger.undone, [('app.Model', 2)])
        self.assertEqual([k for k, _d in ledger.entries], ['object'])
        warnings = [r['plugin_warning']['plugin'] for r in report]
        self.assertEqual(sorted(warnings), ['bad', 'gone'])

    def test_layer_hooks_only_for_created_layers(self):
        seen = []
        self.use(_hook('a', import_layer=lambda d, layer, ctx: seen.append(d)))
        snapshot = {'layer_groups': [{'layers': [
            {'export_id': 'e1', 'plugins': {'a': 1}},
            {'export_id': 'e2', 'plugins': {'a': 2}},
        ]}]}
        ctx = self._ctx([], layer_ids={'e1': 10, 'e2': 11}, created_layer_ids={11})
        from unittest import mock

        with mock.patch('gvsigol_services.models.Layer.objects') as objs:
            objs.filter.return_value.first.return_value = 'capa'
            hooks.import_all(snapshot, 'proj', ctx)
        self.assertEqual(seen, [2])

    def test_map_role(self):
        ctx = self._ctx([], role_map={'a': 'b', 'c': ''})
        self.assertEqual((ctx.map_role('a'), ctx.map_role('c'), ctx.map_role('d')), ('b', None, 'd'))
        ctx.import_permissions = False
        self.assertIsNone(ctx.map_role('a'))


@unittest.skipUnless(apps.is_installed('gvsigol_plugin_geoinsights'), 'geoinsights no instalado')
class GeoInsightsSpecTests(SimpleTestCase):
    def test_remap_spec(self):
        from gvsigol_plugin_geoinsights.project_package_hooks import remap_spec

        spec = {
            'version': 1,
            'widgets': [{'id': 'w1', 'query': {'dataset': {'layer_id': 5}}},
                        {'id': 'w2', 'query': {'dataset': {'layer_id': 6}}},
                        {'id': 't', 'type': 'text'}],
            'controls': [{'id': 'c1', 'dataset': {'layer_id': 5},
                          'targets': [{'layer_id': 6, 'field': 'a'}, {'layer_id': 7, 'field': 'b'}]},
                         {'id': 'c2', 'dataset': {'layer_id': 6}}],
        }
        out, removed = remap_spec(spec, {5: 50, 7: 70})
        self.assertEqual([w['id'] for w in out['widgets']], ['w1', 't'])
        self.assertEqual(out['widgets'][0]['query']['dataset']['layer_id'], 50)
        self.assertEqual(out['controls'], [{'id': 'c1', 'dataset': {'layer_id': 50},
                                            'targets': [{'layer_id': 70, 'field': 'b'}]}])
        self.assertEqual(removed, 3)
        self.assertEqual(spec['widgets'][0]['query']['dataset']['layer_id'], 5)


@unittest.skipUnless(apps.is_installed('gvsigol_plugin_viewer3d'), 'viewer3d no instalado')
class Viewer3DHookTests(SimpleTestCase):
    def test_check_layer(self):
        from unittest import mock

        from gvsigol_plugin_viewer3d import project_package_hooks as v3d

        ctx = hooks.ImportContext('p', None, 'u', [])
        self.assertTrue(v3d.check_layer(None, {}, ctx))
        with mock.patch.object(v3d, '_find_dataset', return_value=None):
            self.assertTrue(v3d.check_layer({'dataset': {'name': 'x'}}, {}, ctx))
            self.assertTrue(v3d.check_layer({'dataset': {'external_url': 'https://u:****@h/t.json'}}, {}, ctx))
            self.assertIsNone(v3d.check_layer({'dataset': {'external_url': 'https://h/t.json'}}, {}, ctx))
        self.assertEqual(v3d._json_text('{"a": 1}'), '{"a": 1}')
        self.assertEqual(v3d._json_text('no'), '')
        self.assertEqual(v3d._json_text({'a': 1}), '{"a": 1}')


class ImportContextTests(SimpleTestCase):
    def test_keeps_the_live_id_map(self):
        id_map = {}
        ctx = hooks.ImportContext('p', None, 'u', [], layer_ids=id_map)
        id_map['e1'] = 10
        self.assertEqual(ctx.layer_id(export_id='e1'), 10)


class PluginReportSummaryTests(SimpleTestCase):
    def test_plugin_rows(self):
        from gvsigol_core.project_package.report_summary import summarize_import_report

        out = summarize_import_report([
            {'plugin_layer_skipped': {'export_id': 'e1', 'layer': 'Edificios', 'layer_type': '3DTILES',
                                      'message': 'sin datos 3D'}},
            {'plugin_warning': {'plugin': 'mcp', 'message': 'SQL desactivado'}},
        ])
        self.assertEqual([s['layer'] for s in out['skipped_layers']], ['Edificios'])
        self.assertEqual(out['skipped_layers'][0]['reason_code'], 'plugin_missing')
        self.assertIn('SQL desactivado', out['warnings'])
