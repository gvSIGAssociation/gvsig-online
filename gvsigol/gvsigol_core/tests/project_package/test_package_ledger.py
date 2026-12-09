# -*- coding: utf-8 -*-
"""Registro de lo creado por una importación y su deshacer (ledger.py)."""
import os
import shutil
import tempfile

from django.test import SimpleTestCase

from gvsigol_core.project_package.ledger import ImportLedger, current, record


class FakeLedger(ImportLedger):
    """Sin GeoServer ni BD: cada deshacer se anota en self.undone."""

    def __init__(self, fail_kinds=()):
        super().__init__(server_id=None)
        self.undone = []
        self.fail_kinds = set(fail_kinds)

    def _undo(self, kind, data):
        if kind in self.fail_kinds:
            raise RuntimeError('boom %s' % kind)
        self.undone.append((kind, data.get('id')))

    def _undo_project(self, gs, touched_groups=None, **data):
        self._undo('project', data)

    def _undo_layer(self, gs, touched_groups=None, **data):
        self._undo('layer', data)

    def _undo_table(self, gs, touched_groups=None, **data):
        self._undo('table', data)

    def _undo_datastore(self, gs, touched_groups=None, **data):
        self._undo('datastore', data)

    def _undo_workspace(self, gs, touched_groups=None, **data):
        self._undo('workspace', data)


class LedgerContextTests(SimpleTestCase):
    def test_record_outside_import_is_noop(self):
        self.assertIsNone(current())
        record('layer', id=1)  # no debe fallar

    def test_context_sets_and_resets(self):
        with FakeLedger() as led:
            self.assertIs(current(), led)
            record('layer', id=7)
        self.assertIsNone(current())
        self.assertEqual(led.entries, [('layer', {'id': 7})])


class LedgerRollbackTests(SimpleTestCase):
    def _filled(self, **kw):
        led = FakeLedger(**kw)
        with led:
            record('workspace', id=1)
            record('datastore', id=2)
            mark = led.mark()
            record('table', id=3)
            record('layer', id=4)
            record('project', id=5)
        return led, mark

    def test_reverse_order(self):
        led, _mark = self._filled()
        self.assertEqual(led.rollback(), [])
        self.assertEqual(
            [k for k, _ in led.undone], ['project', 'layer', 'table', 'datastore', 'workspace'],
        )
        self.assertEqual(led.entries, [])

    def test_rollback_from_mark_keeps_shared(self):
        led, mark = self._filled()
        with led:
            record('datastore', id=9)  # creado por la capa que falla
        led.rollback(to=mark, keep_kinds={'workspace', 'datastore'})
        self.assertEqual([k for k, _ in led.undone], ['project', 'layer', 'table'])
        # Lo conservado sigue en el registro para el deshacer completo.
        self.assertEqual([k for k, _ in led.entries], ['workspace', 'datastore', 'datastore'])
        self.assertEqual(led.summary(), {'workspace': 1, 'datastore': 2})

    def test_only_kinds(self):
        led, mark = self._filled()
        led.rollback(to=mark, only_kinds={'table'})
        self.assertEqual(led.undone, [('table', 3)])
        self.assertEqual(led.kinds_since(mark), {'layer', 'project'})

    def test_errors_do_not_stop_rollback(self):
        led, _mark = self._filled(fail_kinds={'layer'})
        errors = led.rollback()
        self.assertEqual(len(errors), 1)
        self.assertIn('boom layer', errors[0])
        self.assertEqual([k for k, _ in led.undone], ['project', 'table', 'datastore', 'workspace'])

    def test_unknown_kind_reported(self):
        led = FakeLedger()
        led.add('martian', id=1)
        self.assertEqual(led.rollback(), ['no_undo_handler:martian'])


class LedgerFileTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_files_and_dirs(self):
        d = os.path.join(self.tmp, 'lib')
        os.makedirs(d)
        f = os.path.join(d, 'a.svg')
        open(f, 'w').close()
        keep = os.path.join(self.tmp, 'otra')
        os.makedirs(keep)
        open(os.path.join(keep, 'ajeno.svg'), 'w').close()
        led = ImportLedger()
        led.add('dir', path=d)
        led.add('file', path=f)
        led.add('dir', path=keep)  # no vacía: se conserva
        self.assertEqual(led.rollback(), [])
        self.assertFalse(os.path.exists(d))
        self.assertTrue(os.path.isfile(os.path.join(keep, 'ajeno.svg')))


class CleanupPathTests(SimpleTestCase):
    def test_only_package_paths_are_deletable(self):
        from django.test import override_settings

        from gvsigol_core.project_package import cleanup

        tmp = tempfile.mkdtemp()
        try:
            with override_settings(MEDIA_ROOT=tmp):
                priv = os.path.join(tmp, 'restricted', 'project_packages', 'work', 'x')
                os.makedirs(priv)
                self.assertTrue(cleanup._owned_path(priv))
                self.assertFalse(cleanup._owned_path(os.path.join(tmp, 'restricted', 'project_packages')))
                self.assertFalse(cleanup._owned_path(os.path.join(tmp, 'symbol_libraries')))
                self.assertFalse(cleanup._owned_path(os.path.join(priv, '..', '..', '..', '..', 'data')))
                self.assertTrue(cleanup._owned_path(os.path.join(tmp, 'project_package_exports', 'a.zip')))
                self.assertFalse(cleanup._owned_path('/etc/passwd'))
                self.assertFalse(cleanup._remove('/etc/hostname'))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)



class Py36CompatTests(SimpleTestCase):
    """Sustituto de contextvars para Python 3.6 (se fuerza su uso aquí)."""

    def _load_fallback(self):
        import importlib
        import sys
        from unittest import mock

        with mock.patch.dict(sys.modules, {'contextvars': None}):
            import gvsigol_core.project_package._compat as compat

            return importlib.reload(compat)

    def test_fallback_contextvar(self):
        compat = self._load_fallback()
        try:
            import contextvars
            self.assertIsNot(compat.ContextVar, contextvars.ContextVar)
            var = compat.ContextVar('x', default=None)
            self.assertIsNone(var.get())
            t1 = var.set(1)
            t2 = var.set(2)
            self.assertEqual(var.get(), 2)
            var.reset(t2)
            self.assertEqual(var.get(), 1)
            var.reset(t1)
            self.assertIsNone(var.get())
            with self.assertRaises(LookupError):
                compat.ContextVar('y').get()
            self.assertEqual(compat.ContextVar('y').get('d'), 'd')
        finally:
            import importlib
            import gvsigol_core.project_package._compat as compat_mod

            importlib.reload(compat_mod)
