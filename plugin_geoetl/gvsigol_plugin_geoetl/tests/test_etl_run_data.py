"""Historial de ejecuciones, recuento de filas en las conexiones y vista previa de un nodo."""
from unittest import mock

from django.test import SimpleTestCase

from gvsigol_plugin_geoetl import views  # antes que tasks: tasks y views se importan entre sí
from gvsigol_plugin_geoetl import etl_history, etl_preview, etl_rowcount, etl_tasks, tasks
from gvsigol_plugin_geoetl.tests.test_etl_stop import _StatusTestCase


def _node(node_type, node_id, ins=0, outs=1, params=None):
    ports = ([{'name': 'input_%s_%s' % (node_id, i)} for i in range(ins)] +
             [{'name': 'output_%s_%s' % (node_id, i)} for i in range(outs)])
    return {'type': node_type, 'id': node_id, 'alias': node_id, 'ports': ports,
            'entities': [{'parameters': [dict(params or {})]}]}


def _edge(src, tgt, src_port=0, tgt_port=0):
    return {'type': 'draw2d.Connection', 'id': 'e-%s-%s' % (src, tgt),
            'source': {'node': src, 'port': 'output_%s_%s' % (src, src_port)},
            'target': {'node': tgt, 'port': 'input_%s_%s' % (tgt, tgt_port)}}


class TriggerTests(SimpleTestCase):

    def test_trigger(self):
        self.assertEqual(etl_history.trigger_of({'trigger': 'list'}), 'list')
        self.assertEqual(etl_history.trigger_of({'auth_username': 'ana'}), 'editor')
        # Las programadas se guardan sin auth_username
        self.assertEqual(etl_history.trigger_of({'username': 'ana'}), 'scheduled')


class RunCounterTests(SimpleTestCase):

    def counter(self, counts):
        c = etl_rowcount.RunCounter(None, enabled=True, live=False)
        c._cursor = mock.Mock()
        patcher = mock.patch.object(etl_rowcount, 'count_table', side_effect=lambda cur, t: counts[t])
        patcher.start()
        self.addCleanup(patcher.stop)
        return c

    def test_counts_each_output_port(self):
        c = self.counter({'a_ok': (7, False), 'a_ko': (3, False)})
        c.node_started('a', ['out_ok', 'out_ko'])
        c.node_finished('a', ['out_ok', 'out_ko'], ['a_ok', 'a_ko'])
        self.assertEqual(c.snapshot()['nodes']['a']['ports'], {'out_ok': 7, 'out_ko': 3})
        self.assertFalse(c.snapshot()['nodes']['a']['live'])

    def test_loop_iterations_add_up(self):
        c = self.counter({'t': (10, False)})
        for _ in range(3):
            c.node_started('a', ['out'])
            c.node_finished('a', ['out'], ['t'])
        self.assertEqual(c.snapshot()['nodes']['a']['ports'], {'out': 30})

    def test_estimated_count_is_marked(self):
        c = self.counter({'big': (1000000, True)})
        c.node_started('a', ['out'])
        c.node_finished('a', ['out'], ['big'])
        self.assertEqual(c.snapshot()['nodes']['a']['estimated'], ['out'])

    def test_files_and_missing_tables_have_no_count(self):
        c = self.counter({'gone': (None, False)})
        c.node_started('a', ['out', 'raster'])
        c.node_finished('a', ['out', 'raster'], ['gone', None])
        self.assertEqual(c.snapshot()['nodes']['a']['ports'], {})

    def test_live_count_adds_to_previous_iterations(self):
        c = self.counter({'t': (10, False)})
        c.node_started('a', ['out'])
        c.node_finished('a', ['out'], ['t'])
        c.node_started('a', ['out'])
        c._live_update('a', 'out', 4)
        node = c.snapshot()['nodes']['a']
        self.assertEqual(node['ports'], {'out': 14})
        self.assertTrue(node['live'])

    def test_failed_node_stops_being_live(self):
        c = self.counter({})
        c.node_started('a', ['out'])
        c._live_update('a', 'out', 4)
        c.node_failed('a')
        self.assertFalse(c.snapshot()['nodes']['a']['live'])

    def test_disabled_counts_nothing(self):
        c = etl_rowcount.RunCounter(None, enabled=False, live=False)
        c.node_started('a', ['out'])
        c.node_finished('a', ['out'], ['t'])
        self.assertEqual(c.snapshot(), {'nodes': {}})


@mock.patch.object(tasks, 'delete_tables')
class EngineCountsTests(_StatusTestCase):

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(etl_rowcount, 'ETL_ROW_COUNTS', True)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(etl_rowcount, 'count_table', side_effect=lambda cur, t: (len(t), False))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(etl_rowcount, '_connect')
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(etl_rowcount, 'LIVE_INTERVAL', 60)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_counts_reach_the_status_row(self, delete_tables):
        canvas = [_node('input_CountA', 'a'), _node('trans_CountB', 'b', ins=1), _edge('a', 'b')]
        with mock.patch.object(etl_tasks, 'input_CountA', mock.Mock(return_value=['tbl_a']), create=True), \
                mock.patch.object(etl_tasks, 'trans_CountB', mock.Mock(return_value=['tbl_bbb']), create=True), \
                mock.patch.object(tasks.TempETLTable.objects, 'update_or_create'):
            tasks._run_canvas_background_impl({'jsonCanvas': canvas, 'id_ws': None, 'username': 'ana',
                                               'parameters': None, 'concat': False})
        row = self.row()
        self.assertEqual(row.status, 'Success', row.message)
        self.assertEqual(row.node_counts['nodes']['a']['ports'], {'output_a_0': 5})
        self.assertEqual(row.node_counts['nodes']['b']['ports'], {'output_b_0': 7})
        tasks.etl_history.finish_run.assert_called_once()


class PreviewPlanTests(SimpleTestCase):

    def test_only_the_node_and_what_reaches_it(self):
        from gvsigol_plugin_geoetl import etl_graph
        canvas = [_node('input_A', 'a'), _node('input_B', 'b'), _node('trans_C', 'c', ins=1),
                  _node('trans_D', 'd', ins=1), _edge('a', 'c'), _edge('b', 'd')]
        nodes, edges, _ = etl_graph.build_graph(canvas)
        target, included, incoming = etl_preview.plan(nodes, edges, 'c')
        self.assertEqual({nodes[i][1]['id'] for i in included}, {'a', 'c'})
        self.assertEqual(nodes[target][1]['id'], 'c')

    def test_stateful_inputs_are_refused(self):
        from gvsigol_plugin_geoetl import etl_graph
        canvas = [_node('input_Segex', 's'), _node('trans_C', 'c', ins=1), _edge('s', 'c')]
        nodes, edges, _ = etl_graph.build_graph(canvas)
        with self.assertRaises(etl_preview.PreviewError) as ctx:
            etl_preview.plan(nodes, edges, 'c')
        self.assertIn('input_Segex', str(ctx.exception))


@mock.patch.object(tasks, 'delete_tables')
class PreviewEngineTests(_StatusTestCase):
    """La vista previa la ejecuta el motor normal con kwargs['preview']."""

    def setUp(self):
        super().setUp()
        self.limited = []
        self.published = []
        for name, side in (('limit_tables', lambda result, limit=None: self.limited.append(result)),
                           ('publish', lambda node, tables, key, ttl: self.published.append((node['id'], tables))
                            or mock.Mock(session_id='sess'))):
            patcher = mock.patch.object(tasks.etl_preview, name, side_effect=side)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(tasks.TempETLTable.objects, 'update_or_create')
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(tasks, 'get_ttl_hours', return_value=24)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_preview(self, canvas, node_id):
        tasks._run_canvas_background_impl({'jsonCanvas': canvas, 'id_ws': None, 'username': 'ana',
                                           'parameters': None, 'concat': False, 'trigger': 'preview',
                                           'preview': {'node_id': node_id, 'limit': 100}})
        return self.row()

    def test_runs_only_up_to_the_node_and_opens_the_visualizer(self, delete_tables):
        calls = []

        def node(name):
            def run(params):
                calls.append((name, params))
                return ['t_' + params['id']]
            return run
        canvas = [_node('input_PvA', 'a', params={'move': '/tmp/x'}), _node('trans_PvC', 'c', ins=1),
                  _node('output_PvOut', 'o', ins=1, outs=0), _node('input_PvB', 'b'),
                  _edge('a', 'c'), _edge('c', 'o')]
        with mock.patch.object(etl_tasks, 'input_PvA', node('a'), create=True), \
                mock.patch.object(etl_tasks, 'trans_PvC', node('c'), create=True), \
                mock.patch.object(etl_tasks, 'output_PvOut', node('out'), create=True), \
                mock.patch.object(etl_tasks, 'input_PvB', node('b'), create=True), \
                mock.patch.object(etl_tasks, 'move') as move:
            row = self.run_preview(canvas, 'c')
        self.assertEqual(row.status, 'Success', row.message)
        self.assertEqual([name for name, _ in calls], ['a', 'c'])
        move.assert_not_called()
        self.assertEqual(self.limited, [['t_a']])              # solo la fuente se recorta
        self.assertEqual(self.published, [('c', ['t_c'])])
        self.assertEqual(row.visualizer_session_id, 'sess')
        self.assertTrue(row.message.startswith('Preview ready'))

    def test_output_node_shows_what_reaches_it_without_writing(self, delete_tables):
        writer = mock.Mock()
        canvas = [_node('input_PvA', 'a'), _node('output_PvOut', 'o', ins=1, outs=0), _edge('a', 'o')]
        with mock.patch.object(etl_tasks, 'input_PvA', mock.Mock(return_value=['t_a']), create=True), \
                mock.patch.object(etl_tasks, 'output_PvOut', writer, create=True):
            row = self.run_preview(canvas, 'o')
        writer.assert_not_called()
        self.assertEqual(row.status, 'Success', row.message)
        self.assertEqual(self.published, [('o', ['t_a'])])

    def test_refused_preview_is_an_error_with_the_reason(self, delete_tables):
        canvas = [_node('input_Segex', 's'), _node('trans_PvC', 'c', ins=1), _edge('s', 'c')]
        with mock.patch.object(etl_tasks, 'trans_PvC', mock.Mock(), create=True):
            row = self.run_preview(canvas, 'c')
        self.assertEqual(row.status, 'Error')
        self.assertIn('input_Segex', row.message)
        self.assertTrue(row.message.startswith('ERROR: The preview cannot run'))
