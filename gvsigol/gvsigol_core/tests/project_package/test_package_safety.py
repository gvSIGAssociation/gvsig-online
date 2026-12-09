# -*- coding: utf-8 -*-
"""Paquetes manipulados: rutas, tamaño, SQL de vistas, credenciales y HTML."""
import json
import os
import shutil
import tempfile
import zipfile

from django.test import SimpleTestCase, override_settings

from gvsigol_core.project_package.constants import MANIFEST_PATH, PROJECT_JSON
from gvsigol_core.project_package.fingerprint import compare_fingerprints
from gvsigol_core.project_package.manifest import compute_inventory, verify_manifest_against_dir
from gvsigol_core.project_package.safety import (
    PackageSecurityError,
    package_path,
    safe_extract_zip,
    safe_name_component,
    safe_relative_path,
    sanitize_detailed_info_html,
    scrub_layer_secrets,
    scrub_url_credentials,
    validate_snapshot_paths,
    validate_view_sql,
)


def _make_zip(path, entries):
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)


class PathTests(SimpleTestCase):
    def test_relative_paths(self):
        self.assertEqual(safe_relative_path('data/vector/a.gpkg'), 'data/vector/a.gpkg')
        for bad in ('../x', 'a/../../x', '/etc/passwd', 'C:/x', 'a\\b', 'a//b', './a', '', 'a/\x00'):
            with self.assertRaises(PackageSecurityError, msg=bad):
                safe_relative_path(bad)

    def test_name_components(self):
        self.assertEqual(safe_name_component(' iconos '), 'iconos')
        for bad in ('..', '.', '../..', 'a/b', 'a\\b', '', '/opt', 'C:x'):
            with self.assertRaises(PackageSecurityError, msg=bad):
                safe_name_component(bad)

    def test_package_path_stays_inside(self):
        root = tempfile.mkdtemp()
        try:
            self.assertTrue(package_path(root, 'symbology/libraries', 'lib', 'a.svg').startswith(root))
            with self.assertRaises(PackageSecurityError):
                package_path(root, 'symbology/libraries', '..', 'x')
            # Un enlace simbólico dentro del paquete no puede apuntar fuera.
            os.symlink('/etc', os.path.join(root, 'link'))
            with self.assertRaises(PackageSecurityError):
                package_path(root, 'link/passwd')
        finally:
            shutil.rmtree(root, ignore_errors=True)


class ZipTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dest = os.path.join(self.tmp, 'out')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _zip(self, entries):
        path = os.path.join(self.tmp, 'p.zip')
        _make_zip(path, entries)
        return path

    def test_extracts_normal_package(self):
        z = self._zip([('project/project.json', '{}'), ('data/vector/a.gpkg', 'x')])
        safe_extract_zip(z, self.dest)
        self.assertTrue(os.path.isfile(os.path.join(self.dest, 'project', 'project.json')))

    def test_rejects_traversal_entries(self):
        for name in ('../evil.txt', '/abs/evil.txt', 'a/../../evil.txt', 'a\\..\\evil.txt'):
            z = self._zip([(name, 'x')])
            with self.assertRaises(PackageSecurityError, msg=name):
                safe_extract_zip(z, self.dest)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'evil.txt')))

    def test_rejects_duplicates(self):
        z = self._zip([('a.txt', '1'), ('A.TXT', '2')])
        with self.assertRaises(PackageSecurityError):
            safe_extract_zip(z, self.dest)

    @override_settings(GVSIGOL_PROJECT_PACKAGE_MAX_ENTRIES=3)
    def test_rejects_too_many_entries(self):
        z = self._zip([('f%d.txt' % i, 'x') for i in range(5)])
        with self.assertRaises(PackageSecurityError) as ctx:
            safe_extract_zip(z, self.dest)
        self.assertIn('too_many_entries', str(ctx.exception))

    @override_settings(GVSIGOL_PROJECT_PACKAGE_MAX_UNCOMPRESSED_MB=1)
    def test_rejects_zip_bomb(self):
        z = self._zip([('big.bin', b'\0' * (3 * 1024 * 1024))])
        with self.assertRaises(PackageSecurityError) as ctx:
            safe_extract_zip(z, self.dest)
        self.assertIn('uncompressed_too_large', str(ctx.exception))


class ManifestTests(SimpleTestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.root, 'project'))
        with open(os.path.join(self.root, PROJECT_JSON), 'w') as fh:
            fh.write('{}')
        self.manifest = {'inventory': compute_inventory(self.root)}
        os.makedirs(os.path.join(self.root, 'META-INF'))
        with open(os.path.join(self.root, MANIFEST_PATH), 'w') as fh:
            json.dump(self.manifest, fh)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_clean_package(self):
        self.assertEqual(verify_manifest_against_dir(self.manifest, self.root), [])

    def test_undeclared_file(self):
        with open(os.path.join(self.root, 'extra.sh'), 'w') as fh:
            fh.write('x')
        errs = verify_manifest_against_dir(self.manifest, self.root)
        self.assertIn('undeclared_file:extra.sh', errs)

    def test_unsafe_inventory_path(self):
        manifest = {'inventory': self.manifest['inventory'] + [
            {'path': '../../etc/passwd', 'sha256': 'x', 'size': 1}
        ]}
        errs = verify_manifest_against_dir(manifest, self.root)
        self.assertTrue(any(e.startswith('unsafe_path') for e in errs))


class SnapshotTests(SimpleTestCase):
    def _snapshot(self, **layer_extra):
        entry = {'export_id': 'abc', 'layer': {}, 'styles': []}
        entry.update(layer_extra)
        return {'project': {}, 'symbol_libraries': [], 'layer_groups': [{'layers': [entry]}]}

    def test_valid_snapshot(self):
        snap = self._snapshot(
            vector_gpkg='data/vector/abc.gpkg',
            layer_resources=[{'zip_path': 'layer_resources/abc/foto.jpg'}],
            raster_bundle={'files': [{'path_in_zip': 'data/raster/abc/a.tif'}]},
        )
        snap['symbol_libraries'] = [{'name': 'Iconos', 'files': ['pin.svg']}]
        snap['project'] = {'logo_file': 'logo.png'}
        self.assertEqual(validate_snapshot_paths(snap), [])

    def test_malicious_snapshot(self):
        snap = self._snapshot(
            export_id='../x',
            vector_gpkg='/etc/passwd',
            layer_resources=[{'zip_path': '../../../opt/gvsigonline/.env'}],
            raster_bundle={'files': [{'path_in_zip': '/etc/shadow'}]},
            styles=[{'custom_legend_file': '../leg.png'}],
        )
        snap['symbol_libraries'] = [{'name': '../..', 'files': ['../x.py']}]
        snap['project'] = {'logo_file': '../../settings.py'}
        errs = validate_snapshot_paths(snap)
        for label in ('export_id', 'vector_gpkg', 'layer_resource', 'raster_file', 'custom_legend_file',
                      'symbol_library:', 'symbol_library_file', 'project.logo_file'):
            self.assertTrue(any(e.startswith(label) for e in errs), label)


class ViewSqlTests(SimpleTestCase):
    def test_accepts_queries(self):
        ok = [
            ' SELECT t.id, t.geom, t.comment, t.owner FROM public.parcelas t WHERE t.tipo = \'a;b\';',
            'WITH x AS (SELECT 1 AS id) SELECT * FROM x',
            '(SELECT id FROM a) UNION ALL (SELECT id FROM b)',
            'VALUES (1, 2)',
            'SELECT id FROM t -- DROP TABLE t; en un comentario\n',
            'SELECT "delete" FROM t WHERE nombre = \'DROP TABLE x\'',
            'SELECT st_union(geom) AS geom FROM "Capa con espacios" GROUP BY tipo',
        ]
        for sql in ok:
            validate_view_sql(sql)

    def test_strips_trailing_semicolon(self):
        self.assertEqual(validate_view_sql('SELECT 1;  '), 'SELECT 1')

    def test_rejects_dangerous(self):
        bad = [
            'SELECT 1; DROP SCHEMA public CASCADE',
            'SELECT 1; --',
            'DELETE FROM t',
            'INSERT INTO t VALUES (1)',
            'CREATE TABLE x AS SELECT 1',
            'SELECT * INTO nueva FROM t',
            'WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d',
            'SELECT pg_read_file(\'/etc/passwd\')',
            'SELECT * FROM dblink(\'host=x\', \'select 1\') AS t(a int)',
            'SELECT query_to_xml(\'delete from t returning 1\', true, true, \'\')',
            'SELECT * FROM ts_stat(\'delete from t returning 1\')',
            'SELECT set_config(\'role\', \'postgres\', false)',
            'SELECT public."pg_read_file"(\'/etc/passwd\')',
            'DO $$ BEGIN END $$',
            '',
        ]
        for sql in bad:
            with self.assertRaises(PackageSecurityError, msg=sql):
                validate_view_sql(sql)


class SecretsAndHtmlTests(SimpleTestCase):
    def test_url_credentials(self):
        text, changed = scrub_url_credentials('https://user:s3cr3t@wms.example.com/wms?apikey=ABC&layers=x')
        self.assertTrue(changed)
        self.assertNotIn('s3cr3t', text)
        self.assertNotIn('ABC', text)
        self.assertIn('layers=x', text)
        self.assertEqual(scrub_url_credentials('https://wms.example.com/wms?layers=x'),
                         ('https://wms.example.com/wms?layers=x', False))

    def test_layer_secrets(self):
        ld = {'external_params': json.dumps({'url': 'https://u:p@h/wms', 'layers': 'a'})}
        self.assertEqual(scrub_layer_secrets(ld), ['external_params'])
        self.assertNotIn(':p@', ld['external_params'])

    def test_html_untouched_when_safe(self):
        html = '<div class="x"><a href="https://a.b">enlace</a><img src="/media/a.png"></div>'
        self.assertEqual(sanitize_detailed_info_html(html), (html, False))

    def test_html_scripts_removed(self):
        html = ('<div><script>alert(1)</script><img src="x" onerror="alert(2)">'
                '<a href="javascript:alert(3)">x</a><p>texto</p></div>')
        clean, changed = sanitize_detailed_info_html(html)
        self.assertTrue(changed)
        for needle in ('<script', 'onerror', 'javascript:', 'alert'):
            self.assertNotIn(needle, clean)
        self.assertIn('<p>texto</p>', clean)


class FingerprintCompareTests(SimpleTestCase):
    def test_compare(self):
        a = {'groups': [{'title': 'G', 'layers': [{'title': 'L', 'feature_count': 10}]}]}
        b = {'groups': [{'title': 'G', 'layers': [{'title': 'L', 'feature_count': 9}]}]}
        self.assertEqual(compare_fingerprints(a, a), [])
        diffs = compare_fingerprints(a, b)
        self.assertEqual(len(diffs), 1)
        self.assertIn('feature_count', diffs[0])
