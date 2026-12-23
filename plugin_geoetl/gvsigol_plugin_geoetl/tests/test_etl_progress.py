"""Avance dentro de los nodos largos. No usa la base de datos."""
import os
import tempfile
from unittest import TestCase, mock

from gvsigol_plugin_geoetl import views  # noqa: F401  (antes que tasks: importación circular)
from gvsigol_plugin_geoetl import etl_ai, etl_cancel, etl_progress, etl_tasks, tasks


class ReporterTest(TestCase):
    def setUp(self):
        self.addCleanup(etl_cancel.set_reporter, None)

    def run_node(self, node_idx, nodes, steps):
        with mock.patch.object(tasks, '_set_etl_celery_progress') as progress, \
                mock.patch.object(tasks.ETLstatus, 'objects'), \
                mock.patch.object(etl_cancel, '_CHECK_INTERVAL', 0):
            etl_cancel.set_reporter(tasks._node_reporter(None, 1, 'Running: n1 x (1/2)', node_idx, nodes))
            for step in steps:
                etl_cancel.report(*step)
        return [(int(c.args[1]), c.args[2]) for c in progress.call_args_list]

    def test_progress_never_goes_back(self):
        self.assertEqual([tasks._node_start_progress(i, 2) for i in (1, 2)], [10, 50])
        seen = self.run_node(1, 2, [(0, 100), (50, 100), (100, 100)])
        self.assertEqual(seen, [(10, 'Running: n1 x (1/2) · 0/100 (0%)'), (30, 'Running: n1 x (1/2) · 50/100 (50%)'),
                                (50, 'Running: n1 x (1/2) · 100/100 (100%)')])

    def test_unknown_or_short_total_shows_only_the_rows(self):
        self.assertEqual(self.run_node(2, 2, [(500, None)]), [(50, 'Running: n1 x (1/2) · 500')])
        self.assertEqual(self.run_node(1, 1, [(50, 100), (120, 100)])[1], (50, 'Running: n1 x (1/2) · 120'))

    def test_sleep_can_be_stopped(self):
        with mock.patch.object(etl_cancel.time, 'sleep') as sleep, \
                mock.patch.object(etl_cancel, 'check', side_effect=[None, None, etl_cancel.EtlCancelled()]):
            with self.assertRaises(etl_cancel.EtlCancelled):
                etl_cancel.sleep(3600)
        self.assertEqual(sleep.call_count, 2)

    def test_ai_text_reports_each_batch(self):
        with mock.patch.object(etl_cancel, 'report') as report:
            etl_ai.transform([(str(i), 'a') for i in range(5)], ['a'], 'normalize', 'x', ['out'], lambda s, u: '[]', 2)
        self.assertEqual([c.args for c in report.call_args_list], [(0, 5), (2, 5), (4, 5)])


class CountTest(TestCase):
    def write(self, content):
        f = tempfile.NamedTemporaryFile(suffix='.csv', delete=False)
        self.addCleanup(os.unlink, f.name)
        with f:
            f.write(content)
        return f.name

    def test_csv_rows(self):
        path = self.write(b'a,b\n1,"uno\ndos ""x"""\n2,b')
        self.assertEqual(etl_progress.csv_rows([path], 1), 2)
        self.assertEqual(etl_progress.csv_rows([path, path], 1), 4)
        self.assertIsNone(etl_progress.csv_rows(['/no/existe.csv'], 1))

    def test_excel_rows(self):
        import openpyxl
        wb = openpyxl.Workbook()
        for i in range(8):
            wb.active.append([i, 'x'])
        path = self.write(b'').replace('.csv', '.xlsx')
        self.addCleanup(os.unlink, path)
        wb.save(path)
        with mock.patch.object(etl_tasks, 'excel_fs_path', side_effect=lambda p: p), \
                mock.patch.object(etl_tasks, 'normalize_excel_read_params', return_value=(0, None, 0)):
            self.assertEqual(etl_tasks.excel_rows([path, path], {}), 14)
            self.assertIsNone(etl_tasks.excel_rows([path, '/no/existe.xlsx'], {}))

    def test_sqlserver_limit_is_always_removed(self):
        for failure in (None, RuntimeError('timeout')):
            conn = mock.MagicMock()
            limits = []
            type(conn._conn).query_timeout = mock.PropertyMock(side_effect=limits.append)
            conn.cursor.return_value.execute.side_effect = failure
            conn.cursor.return_value.fetchone.return_value = (7,)
            self.assertEqual(etl_progress.sqlserver_rows(lambda: conn, 'a.b.c'), None if failure else 7)
            self.assertEqual(limits, [etl_progress.COUNT_TIMEOUT, 0])
            conn.close.assert_called_once()

    def test_oracle_rows(self):
        with mock.patch('cx_Oracle.connect') as connect:
            connect.return_value.cursor.return_value.fetchone.return_value = (9,)
            self.assertEqual(etl_progress.oracle_rows('u', 'p', 'd', 'SELECT 1'), 9)
            self.assertEqual(connect.return_value.callTimeout, etl_progress.COUNT_TIMEOUT * 1000)
            connect.return_value.cursor.return_value.execute.side_effect = RuntimeError('ORA')
            self.assertIsNone(etl_progress.oracle_rows('u', 'p', 'd', 'SELECT 1'))
