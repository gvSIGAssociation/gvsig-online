"""Versiones de los procesos, nodo «Comprobar datos» y lanzamiento por API (sin base de datos)."""
import json
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from gvsigol_plugin_geoetl import views  # antes que tasks: tasks y views se importan entre sí
from gvsigol_plugin_geoetl import etl_api, etl_quality, etl_tasks, etl_versions, tasks
from gvsigol_plugin_geoetl.tests.test_etl_stop import _StatusTestCase


def _node(node_type, node_id, params=None, name='', x=0, y=0, ports=('in', 'out')):
    return {'type': node_type, 'id': node_id, 'alias': 'n-' + node_id, 'name': name, 'x': x, 'y': y,
            'ports': [{'name': '%s_%s' % (p, node_id)} for p in ports],
            'entities': [{'parameters': [dict(params or {})]}]}


def _edge(src, tgt):
    return {'type': 'draw2d.Connection', 'id': 'e-%s-%s' % (src, tgt),
            'source': {'node': src, 'port': 'out_' + src}, 'target': {'node': tgt, 'port': 'in_' + tgt}}


class VersionDiffTests(SimpleTestCase):

    def test_identical(self):
        canvas = json.dumps([_node('input_Csv', 'a'), _node('output_Postgis', 'b'), _edge('a', 'b')])
        change = etl_versions.diff(canvas, canvas)
        self.assertTrue(change['identical'])

    def test_added_removed_and_connections(self):
        old = json.dumps([_node('input_Csv', 'a'), _node('trans_Filter', 'f'), _edge('a', 'f')])
        new = json.dumps([_node('input_Csv', 'a'), _node('output_Postgis', 'b'), _edge('a', 'b')])
        change = etl_versions.diff(old, new, labels={'output_Postgis': 'PostGIS'})
        # Los nodos se identifican por su alias (n-…), que el editor conserva al reabrir el proceso
        self.assertEqual([n['id'] for n in change['added']], ['n-b'])
        self.assertEqual(change['added'][0]['type_label'], 'PostGIS')
        self.assertEqual([n['id'] for n in change['removed']], ['n-f'])
        self.assertEqual([(c['from']['id'], c['to']['id']) for c in change['connections_added']], [('n-a', 'n-b')])
        self.assertEqual([(c['from']['id'], c['to']['id']) for c in change['connections_removed']], [('n-a', 'n-f')])
        self.assertFalse(change['identical'])

    def test_changed_parameters_ignore_schemas(self):
        old = json.dumps([_node('trans_Filter', 'f', {'attr': 'a', 'schema': ['x'], 'value': '1'})])
        new = json.dumps([_node('trans_Filter', 'f', {'attr': 'b', 'schema': ['y'], 'value': '1'})])
        change = etl_versions.diff(old, new)
        self.assertEqual(change['changed'][0]['params'], [{'key': 'attr', 'old': 'a', 'new': 'b'}])

    def test_empty_values_are_the_same(self):
        old = json.dumps([_node('trans_Filter', 'f', {'attr': ''})])
        new = json.dumps([_node('trans_Filter', 'f', {'attr': []})])
        self.assertTrue(etl_versions.diff(old, new)['identical'])

    def test_renamed_and_moved(self):
        old = json.dumps([_node('trans_Filter', 'f', name='Old', x=1), _node('trans_Filter', 'g', x=1)])
        new = json.dumps([_node('trans_Filter', 'f', name='New', x=1), _node('trans_Filter', 'g', x=50)])
        change = etl_versions.diff(old, new)
        self.assertEqual(change['renamed'][0]['old_name'], 'Old')
        self.assertEqual(change['moved'], 1)
        self.assertEqual(etl_versions.summary(change)['changed'], 1)

    def test_connection_through_port_names_only(self):
        # Conexiones antiguas sin «node»: el nodo sale del nombre del puerto
        edge = {'type': 'draw2d.Connection', 'source': {'port': 'out_a'}, 'target': {'port': 'in_b'}}
        new = json.dumps([_node('input_Csv', 'a'), _node('output_Postgis', 'b'), edge])
        old = json.dumps([_node('input_Csv', 'a'), _node('output_Postgis', 'b')])
        self.assertEqual(len(etl_versions.diff(old, new)['connections_added']), 1)

    def test_reopening_the_editor_changes_ids_but_not_aliases(self):
        # El editor da ids nuevos a los nodos cada vez que abre el proceso; el alias (n1, n2…) se conserva
        def canvas(suffix, attr):
            a = _node('input_Csv', 'a' + suffix); a['alias'] = 'n1'
            f = _node('trans_Filter', 'f' + suffix, {'attr': attr}); f['alias'] = 'n2'
            return json.dumps([a, f, _edge('a' + suffix, 'f' + suffix)])
        self.assertTrue(etl_versions.diff(canvas('1', 'x'), canvas('2', 'x'))['identical'])
        change = etl_versions.diff(canvas('1', 'x'), canvas('2', 'y'))
        self.assertEqual([n['id'] for n in change['changed']], ['n2'])
        self.assertEqual(change['added'] + change['removed'] + change['connections_added'], [])

    def test_broken_json_is_an_empty_canvas(self):
        change = etl_versions.diff('no json', json.dumps([_node('input_Csv', 'a')]))
        self.assertEqual(len(change['added']), 1)
        self.assertEqual(etl_versions.node_count('[]'), 0)

    def test_long_values_are_cut(self):
        old = json.dumps([_node('trans_Calculator', 'c', {'expr': 'x' * 500})])
        new = json.dumps([_node('trans_Calculator', 'c', {'expr': 'y' * 500})])
        value = etl_versions.diff(old, new)['changed'][0]['params'][0]['new']
        self.assertLessEqual(len(value), etl_versions.MAX_VALUE_TEXT)
        self.assertTrue(value.endswith('…'))


class ApiTokenTests(SimpleTestCase):

    def ws(self, user_params=None, concat=False, token=None):
        params = {'db': '', 'json-user-params': user_params if user_params is not None else {'fecha': '2026-01-01'}}
        return SimpleNamespace(parameters=json.dumps(params), concat=concat,
                               api_token_hash=etl_api.hash_token(token) if token else '')

    def test_token_matches_only_its_hash(self):
        token = etl_api.new_token()
        ws = self.ws(token=token)
        self.assertTrue(etl_api.token_matches(ws, token))
        self.assertFalse(etl_api.token_matches(ws, token + 'x'))
        self.assertFalse(etl_api.token_matches(ws, ''))
        self.assertFalse(etl_api.token_matches(self.ws(), token))   # revocado: sin hash
        self.assertGreaterEqual(len(token), 40)
        self.assertEqual(etl_api.hint(token), token[-4:])

    def test_without_overrides_keeps_saved_parameters(self):
        ws = self.ws()
        self.assertEqual(etl_api.run_parameters(ws, None), json.loads(ws.parameters))

    def test_override_known_parameter(self):
        params = etl_api.run_parameters(self.ws(), {'fecha': '2026-12-22'})
        self.assertEqual(params['json-user-params'], {'fecha': '2026-12-22'})

    def test_unknown_parameter_is_rejected(self):
        with self.assertRaisesRegex(etl_api.InvalidParameters, 'Unknown parameters: otro. Allowed: fecha'):
            etl_api.run_parameters(self.ws(), {'otro': 1})

    def test_unsafe_text_is_rejected(self):
        for value in ("x' OR '1'='1", 'a; DROP TABLE t', 'a -- b', '../../etc', 'a\\b', 'a\nb', 'a /* b'):
            with self.assertRaises(etl_api.InvalidParameters, msg=value):
                etl_api.run_parameters(self.ws(), {'fecha': value})

    def test_safe_texts_and_scalars_pass(self):
        for value in ('2026-12-22', 'Valencia centro', 'ruta/a:b', 3, 2.5, True, None):
            etl_api.run_parameters(self.ws(), {'fecha': value})

    def test_objects_are_rejected(self):
        with self.assertRaises(etl_api.InvalidParameters):
            etl_api.run_parameters(self.ws(), {'fecha': {'a': 1}})
        with self.assertRaises(etl_api.InvalidParameters):
            etl_api.run_parameters(self.ws(), ['fecha'])

    def test_concatenation_takes_no_parameters(self):
        with self.assertRaises(etl_api.InvalidParameters):
            etl_api.run_parameters(self.ws(concat=True), {'fecha': 'x'})

    def test_saved_parameters_are_not_modified(self):
        ws = self.ws()
        etl_api.run_parameters(ws, {'fecha': '2026-12-22'})
        self.assertEqual(json.loads(ws.parameters)['json-user-params'], {'fecha': '2026-01-01'})


class CheckRulesTests(SimpleTestCase):

    def test_defaults(self):
        rules = etl_quality.parse_rules({})
        self.assertEqual(rules['on_fail'], etl_quality.STOP)
        self.assertIsNone(rules['min_rows'])
        self.assertFalse(rules['geom_valid'])

    def test_parse_all_rules(self):
        rules = etl_quality.parse_rules({
            'on-fail': 'warn', 'min-rows': '10', 'max-change-pct': '20,5', 'geom-valid': 'true',
            'geom-type': 'polygon', 'unique-columns': ['id', ''],
            'null-rules': [{'column': 'a', 'max-pct': '5'}, {'column': '', 'max-pct': '1'}, {'column': 'b', 'max-pct': ''}]})
        self.assertEqual(rules['on_fail'], etl_quality.WARN)
        self.assertEqual(rules['min_rows'], 10)
        self.assertEqual(rules['max_change_pct'], 20.5)
        self.assertEqual(rules['geom_type'], 'POLYGON')
        self.assertEqual(rules['unique'], ['id'])
        self.assertEqual(rules['nulls'], [{'column': 'a', 'max_pct': 5.0}])

    def test_invalid_values(self):
        for params in ({'min-rows': 'x'}, {'min-rows': '-1'}, {'geom-type': 'CIRCLE'}, {'max-change-pct': '-3'},
                       {'null-rules': [{'column': 'a', 'max-pct': '120'}]}):
            with self.assertRaises(ValueError, msg=params):
                etl_quality.parse_rules(params)


class _FakeConn:
    def __init__(self):
        self.committed = False

    def cursor(self):
        return mock.Mock()

    def commit(self):
        self.committed = True

    def rollback(self):
        pass

    def close(self):
        pass


class CheckRunTests(SimpleTestCase):

    def setUp(self):
        etl_quality.reset_warnings()
        self.conn = _FakeConn()
        for name, value in (('_connect', mock.Mock(return_value=self.conn)), ('_copy', mock.Mock()),
                            ('_baseline', mock.Mock(return_value=100)), ('_save_baseline', mock.Mock())):
            patcher = mock.patch.object(etl_quality, name, value)
            setattr(self, name.strip('_'), patcher.start())
            self.addCleanup(patcher.stop)

    def dicc(self, **params):
        base = {'data': ['src'], 'id': 'node1', 'id_ws': 7, '_alias': 'n3'}
        base.update(params)
        return base

    def test_pass_copies_and_moves_the_baseline(self):
        with mock.patch.object(etl_quality, 'evaluate', return_value=(98, [])) as evaluate:
            self.assertEqual(etl_quality.run(self.dicc(**{'min-rows': '1'})), ['node1'])
        evaluate.assert_called_once()
        self.assertEqual(evaluate.call_args.kwargs['previous_count'], 100)
        self.save_baseline.assert_called_once_with(7, 'node1', 98)
        self.copy.assert_called_once()
        self.assertTrue(self.conn.committed)

    def test_baseline_uses_the_short_node_id(self):
        with mock.patch.object(etl_quality, 'evaluate', return_value=(4, [])) as evaluate:
            etl_quality.run(self.dicc(_node_key='n3', **{'min-rows': '1'}))
        self.baseline.assert_called_once_with(7, 'n3')
        self.save_baseline.assert_called_once_with(7, 'n3', 4)

    def test_stop_raises_and_keeps_the_baseline(self):
        with mock.patch.object(etl_quality, 'evaluate', return_value=(0, ['0 rows, at least 1 expected'])):
            with self.assertRaisesRegex(etl_quality.DataCheckFailed, 'Data check failed: 0 rows'):
                etl_quality.run(self.dicc(**{'min-rows': '1'}))
        self.save_baseline.assert_not_called()
        self.copy.assert_not_called()

    def test_warn_goes_on_and_collects_the_warning(self):
        with mock.patch.object(etl_quality, 'evaluate', return_value=(5, ['too few'])):
            self.assertEqual(etl_quality.run(self.dicc(**{'on-fail': 'warn', 'min-rows': '9'})), ['node1'])
        self.assertEqual(etl_quality.warnings(), ['Data check failed: too few. (n3)'])
        self.save_baseline.assert_called_once_with(7, 'node1', 5)
        self.copy.assert_called_once()

    def test_preview_does_not_check(self):
        with mock.patch.object(etl_quality, 'evaluate') as evaluate:
            etl_quality.run(self.dicc(_preview=True, **{'min-rows': '1000'}))
        evaluate.assert_not_called()
        self.save_baseline.assert_not_called()
        self.copy.assert_called_once()

    def test_node_function_is_registered(self):
        self.assertTrue(callable(etl_tasks.trans_CheckData))


class _Cursor:
    """Cursor que responde por orden a las consultas de evaluate()."""

    def __init__(self, columns, answers):
        self.columns = columns
        self.answers = list(answers)
        self.queries = []

    def execute(self, query, params=None):
        self.queries.append(query)

    def fetchall(self):
        return self.columns

    def fetchone(self):
        return self.answers.pop(0)


class CheckEvaluateTests(SimpleTestCase):

    def rules(self, **params):
        return etl_quality.parse_rules(params)

    def test_every_rule_reports_its_problem(self):
        cur = _Cursor([('id', 'int4'), ('name', 'varchar'), ('wkb_geometry', 'geometry')], [
            (10,),        # filas
            (4,),         # vacíos de name
            (1, 2),       # sin geometría, inválidas
            (3,),         # de otro tipo
            (2, 5),       # claves repetidas
        ])
        rows, problems = etl_quality.evaluate(cur, 't', self.rules(**{
            'min-rows': '20', 'null-rules': [{'column': 'name', 'max-pct': '10'}], 'geom-valid': 'true',
            'geom-type': 'POINT', 'unique-columns': ['id'], 'max-change-pct': '50'}), previous_count=30)
        self.assertEqual(rows, 10)
        self.assertEqual(problems, [
            '10 rows, at least 20 expected',
            'column "name" has 4 empty values (40 %), at most 10 % allowed',
            '2 invalid geometries',
            '1 rows without geometry',
            '3 geometries are not of type POINT',
            '2 values of id are repeated (5 rows)',
            '10 rows instead of 30 last time (66.67 % change, at most 50 % allowed)',
        ])

    def test_all_good(self):
        cur = _Cursor([('id', 'int4')], [(10,), (0,), (0, 0)])
        rows, problems = etl_quality.evaluate(cur, 't', self.rules(**{
            'min-rows': '10', 'null-rules': [{'column': 'id', 'max-pct': '0'}], 'unique-columns': ['id'],
            'max-change-pct': '10'}), previous_count=10)
        self.assertEqual(problems, [])

    def test_missing_columns_and_geometry(self):
        cur = _Cursor([('id', 'int4')], [(3,)])
        _, problems = etl_quality.evaluate(cur, 't', self.rules(**{
            'null-rules': [{'column': 'x', 'max-pct': '1'}], 'geom-valid': 'true', 'unique-columns': ['y']}))
        self.assertEqual(problems, ['column "x" not found', 'the data has no geometry column', 'column "y" not found'])

    def test_first_run_is_not_compared(self):
        cur = _Cursor([('id', 'int4')], [(3,)])
        _, problems = etl_quality.evaluate(cur, 't', self.rules(**{'max-change-pct': '1'}), previous_count=None)
        self.assertEqual(problems, [])


@mock.patch.object(tasks, 'delete_tables')
class EngineWarningTests(_StatusTestCase):
    """Los avisos de «Comprobar datos» van al mensaje final; un «parar» deja el proceso en Error."""

    def run_canvas(self, node):
        canvas = [{'type': 'input_ChkA', 'id': 'a', 'entities': [{'parameters': [{}]}], 'ports': []}]
        with mock.patch.object(etl_tasks, 'input_ChkA', node, create=True):
            tasks._run_canvas_background_impl({
                'jsonCanvas': canvas, 'id_ws': None, 'username': 'ana', 'parameters': None, 'concat': False,
            })

    def test_warnings_are_added_to_the_success_message(self, delete_tables):
        def node(params):
            etl_quality._warnings.append('Data check failed: too few. (n1)')
            return ['t']
        self.run_canvas(node)
        self.assertEqual(self.row().status, 'Success')
        self.assertEqual(self.row().message,
                         'Process has been executed successfully. Warnings: Data check failed: too few. (n1)')

    def test_warnings_of_a_previous_run_do_not_leak(self, delete_tables):
        etl_quality._warnings.append('old warning')
        self.run_canvas(lambda params: ['t'])
        self.assertEqual(self.row().message, 'Process has been executed successfully')

    def test_stop_ends_in_error(self, delete_tables):
        def node(params):
            raise etl_quality.DataCheckFailed('Data check failed: 0 rows, at least 1 expected.')
        self.run_canvas(node)
        self.assertEqual(self.row().status, 'Error')
        self.assertIn('Data check failed: 0 rows', self.row().message)
