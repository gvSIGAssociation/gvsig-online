# -*- coding: utf-8 -*-
"""Historial de paquetes: fallos registrados, trabajos colgados, filtros y limpieza."""
import datetime
import uuid
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.utils import timezone, translation

from gvsigol_core.models import ProjectPackageActivityLog as Log
from gvsigol_core.models import ProjectPackageExportJob as EJ
from gvsigol_core.models import ProjectPackageImportJob as IJ
from gvsigol_core.project_package import activity_log as al


def _export_job(user='ana', status=EJ.ST_RUNNING, minutes_ago=30, task_id='t-1'):
    job = EJ.objects.create(created_by=user, status=status, project_id=None,
                            project_name='Proyecto %s' % user, celery_task_id=task_id)
    EJ.objects.filter(pk=job.pk).update(created_at=timezone.now() - datetime.timedelta(minutes=minutes_ago))
    job.refresh_from_db()
    return job


class FormattingTests(SimpleTestCase):
    def test_duration(self):
        self.assertEqual(al.format_duration(45), '45 s')
        self.assertEqual(al.format_duration(80), '1 min 20 s')
        self.assertEqual(al.format_duration(120), '2 min')
        self.assertEqual(al.format_duration(7500), '2 h 5 min')
        self.assertEqual(al.format_duration(None), '')

    def test_failure_reason(self):
        with translation.override('en'):
            self.assertEqual(al.failure_outcome({'error': 'Cancelled by user'}), al.OUTCOME_CANCELLED)
            self.assertEqual(al.failure_outcome({'stage': 'preflight', 'error': 'x'}), al.OUTCOME_INVALID)
            self.assertEqual(al.failure_outcome({'error': 'Time limit exceeded (60 s)'}), al.OUTCOME_TIMEOUT)
            self.assertIn('valid ZIP', al.failure_reason({'stage': 'preflight', 'errors': ['invalid_zip:bad']}))
            self.assertIn('(9.9)', al.failure_reason({'error': 'unsupported_version:9.9'}))
            self.assertIn('permissions', al.failure_reason({'error': "[Errno 13] Permission denied: '/x'"}))
            self.assertTrue(al.failure_reason({'error': 'x' * 500}).endswith('…'))


class RecordingTests(TestCase):
    def test_export_failure_once(self):
        job = _export_job(status=EJ.ST_FAILED)
        al.record_export_failure(job, 'boom')
        al.record_export_failure(job, 'boom')
        entries = Log.objects.filter(operation=Log.OP_EXPORT)
        self.assertEqual(entries.count(), 1)
        self.assertEqual(entries[0].status, Log.ST_FAILED)
        self.assertEqual(entries[0].project_name, 'Proyecto ana')

    def test_import_failure_single_row(self):
        job = IJ.objects.create(created_by='ana', status=IJ.ST_FAILED, zip_path='/nope.zip',
                                manifest_json={'source_project_name': 'Origen'})
        al.record_failed_import_activity(job, 'primero')
        al.record_failed_import_activity(job, 'segundo', outcome=al.OUTCOME_INTERRUPTED)
        entries = Log.objects.filter(import_job_id=job.id)
        self.assertEqual(entries.count(), 1)
        self.assertEqual(entries[0].project_name, 'Origen')
        self.assertEqual(entries[0].summary_json['outcome'], al.OUTCOME_INTERRUPTED)

    def test_keep_limit(self):
        with self.settings(GVSIGOL_PROJECT_PACKAGE_ACTIVITY_KEEP=al.RECENT_ACTIVITY_LIMIT):
            for i in range(al.RECENT_ACTIVITY_LIMIT + 3):
                al.record_export_failure(_export_job(status=EJ.ST_FAILED), 'x')
        self.assertEqual(Log.objects.count(), al.RECENT_ACTIVITY_LIMIT)


class ReapTests(TestCase):
    def setUp(self):
        cache.delete('gvsigol_pp_reap_stale_jobs')

    def test_running_export_without_worker_is_interrupted(self):
        dead = _export_job(task_id='muerta')
        alive = _export_job(user='bea', task_id='viva')
        n = al.reap_stale_jobs(force=True, active_ids_fn=lambda: {'viva'})
        self.assertEqual(n, 1)
        dead.refresh_from_db()
        alive.refresh_from_db()
        self.assertEqual(dead.status, EJ.ST_FAILED)
        self.assertEqual(alive.status, EJ.ST_RUNNING)
        entry = Log.objects.get(operation=Log.OP_EXPORT)
        self.assertEqual(entry.summary_json['outcome'], al.OUTCOME_INTERRUPTED)

    def test_no_worker_answer_keeps_recent_jobs(self):
        job = _export_job(task_id='x')
        self.assertEqual(al.reap_stale_jobs(force=True, active_ids_fn=lambda: None), 0)
        job.refresh_from_db()
        self.assertEqual(job.status, EJ.ST_RUNNING)

    def test_recent_job_is_not_touched(self):
        _export_job(task_id='x', minutes_ago=1)
        self.assertEqual(al.reap_stale_jobs(force=True, active_ids_fn=lambda: set()), 0)

    def test_queued_import_waits_until_started(self):
        queued = IJ.objects.create(created_by='ana', status=IJ.ST_RUNNING, zip_path='/a.zip', celery_task_id='pre')
        started = IJ.objects.create(created_by='ana', status=IJ.ST_RUNNING, zip_path='/b.zip', celery_task_id='imp',
                                    summary_json={'started_at': timezone.now().isoformat()})
        IJ.objects.update(created_at=timezone.now() - datetime.timedelta(minutes=30))
        self.assertEqual(al.reap_stale_jobs(force=True, active_ids_fn=lambda: set()), 1)
        queued.refresh_from_db()
        started.refresh_from_db()
        self.assertEqual(queued.status, IJ.ST_RUNNING)
        self.assertEqual(started.status, IJ.ST_FAILED)

    def test_throttled(self):
        _export_job(task_id='x')
        cache.add('gvsigol_pp_reap_stale_jobs', 1, 60)
        self.assertEqual(al.reap_stale_jobs(active_ids_fn=lambda: set()), 0)


class ScopeAndClearTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user('ana_pp_test', is_staff=True)
        self.other = User.objects.create_user('bea_pp_test', is_staff=True)
        self.root = User.objects.create_superuser('root_pp_test', 'r@x.invalid', 'x')
        for user, status in (('ana_pp_test', Log.ST_OK), ('ana_pp_test', Log.ST_FAILED), ('bea_pp_test', Log.ST_FAILED)):
            Log.objects.create(operation=Log.OP_EXPORT, status=status, created_by=user, project_name='p ' + user)

    def test_scope(self):
        self.assertEqual(al.activity_queryset(self.staff).count(), 2)
        self.assertEqual(al.activity_queryset(self.root).count(), 3)
        self.assertEqual(al.activity_queryset(self.root, problems=True).count(), 2)
        self.assertEqual(al.activity_queryset(self.root, query='bea').count(), 1)
        self.assertEqual(al.activity_queryset(self.root, operation='import').count(), 0)

    def test_clear_failed_only_own(self):
        self.assertEqual(al.clear_failed_activity(self.staff), 1)
        self.assertEqual(Log.objects.filter(status=Log.ST_FAILED).count(), 1)
        self.assertEqual(Log.objects.filter(created_by='ana_pp_test').count(), 1)

    def test_clear_failed_superuser_removes_jobs(self):
        job = _export_job(user='bea_pp_test', status=EJ.ST_FAILED)
        Log.objects.filter(created_by='bea_pp_test').update(summary_json={'export_job_id': str(job.pk)})
        self.assertEqual(al.clear_failed_activity(self.root), 2)
        self.assertFalse(EJ.objects.filter(pk=job.pk).exists())

    def test_page_renders(self):
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.contrib.sessions.backends.db import SessionStore

        from gvsigol_core import views

        for user in (self.staff, self.root):
            request = RequestFactory().get('/x/', {'status': 'problems', 'q': 'p'})
            request.user = user
            request.session = SessionStore()
            request._messages = FallbackStorage(request)
            with mock.patch.object(al, 'reap_stale_jobs', return_value=0):
                response = views.project_package_activity_log(request)
            self.assertEqual(response.status_code, 200)
            html = response.content.decode('utf-8')
            self.assertIn('pp-op', html)
            self.assertIn('pp-clear-btn', html)
            self.assertEqual('bea_pp_test' in html, user.is_superuser)


class DecorateRowsTests(TestCase):
    def test_export_and_import_facts(self):
        with translation.override('en'):
            exp = Log.objects.create(operation=Log.OP_EXPORT, status=Log.ST_OK, created_by='a',
                                     summary_json={'layer_count': 3, 'zip_size': 2048, 'duration_s': 80,
                                                   'export_job_id': str(uuid.uuid4())})
            imp = Log.objects.create(operation=Log.OP_IMPORT, status=Log.ST_PARTIAL, created_by='a',
                                     import_job_id=uuid.uuid4(),
                                     summary_json={'counts': {'imported': 1, 'reused': 2, 'skipped': 1},
                                                   'skipped_layers': [{'layer': 'x', 'reason_code': 'plugin_missing'}]})
            rows = {r['operation']: r for r in al.decorate_rows([exp, imp], retention_days=7)}
        exp_facts = [f['text'] for f in rows['export']['facts']]
        self.assertIn('3 layers', exp_facts)
        self.assertIn('1 min 20 s', exp_facts)
        self.assertIn('Download expired', exp_facts)
        imp_facts = [f['text'] for f in rows['import']['facts']]
        self.assertEqual(imp_facts[:3], ['1 layer created', '2 reused', '1 skipped'])
        self.assertTrue(rows['import']['ago'].endswith('ago'))
        # Su trabajo no existe: sin enlace al informe (daría 404)
        self.assertFalse(rows['import']['has_report'])
