# -*- coding: utf-8 -*-
"""
Celery tasks for async project package export and import.

Export flow:
  1. View creates ProjectPackageExportJob (status=pending) and calls export_project_task
  2. Task builds the ZIP, saves it to disk, updates job.status = done/failed
  3. Status polling endpoint reads job.status; download endpoint serves the ZIP

Import flow:
  1. Upload view stores the ZIP and creates the ImportJob (draft)
  2. preflight_import_task extracts and validates the package (draft -> preflight_ok/failed)
  3. Wizard view saves wizard_json and calls import_project_task
  4. Task calls commit_job() which updates job.status = committed/failed internally

Cancelación: la vista marca 'cancel_requested' (export_options_json en la
exportación, wizard_json en la importación) y la tarea lo comprueba entre capas.
La importación cancelada deshace todo lo creado (ver ledger.py).

Límites de tiempo (segundos, ajustables en settings):
  GVSIGOL_PROJECT_PACKAGE_EXPORT_TIME_LIMIT  (por defecto 6 h)
  GVSIGOL_PROJECT_PACKAGE_IMPORT_TIME_LIMIT  (por defecto 6 h)
Al agotarse el límite blando la importación se deshace igual que si fallara.
"""

import os
import time

from celery.exceptions import SoftTimeLimitExceeded
from celery.utils.log import get_task_logger
from django.conf import settings
from django.utils import timezone

from gvsigol.celery import app

logger = get_task_logger(__name__)

_DEFAULT_TIME_LIMIT = 6 * 3600
# Margen entre el límite blando (se deshace la importación) y el duro (se mata el proceso).
_HARD_LIMIT_MARGIN = 1800


def _time_limit(name):
    try:
        return int(getattr(settings, name, _DEFAULT_TIME_LIMIT))
    except (TypeError, ValueError):
        return _DEFAULT_TIME_LIMIT


EXPORT_SOFT_LIMIT = _time_limit('GVSIGOL_PROJECT_PACKAGE_EXPORT_TIME_LIMIT')
IMPORT_SOFT_LIMIT = _time_limit('GVSIGOL_PROJECT_PACKAGE_IMPORT_TIME_LIMIT')


class ExportCancelled(Exception):
    pass


def _export_zip_dir():
    """Directory where export ZIPs are stored until download.

    Bajo MEDIA_ROOT/restricted (Apache no lo sirve): el ZIP solo se descarga con
    la vista export_job_download, que exige login y ser el propietario.
    """
    from gvsigol_core.project_package.safety import private_storage_dir

    return private_storage_dir('exports')


def _progress(task, percent, step=''):
    """Emit a Celery PROGRESS state so callers can poll progress."""
    task.update_state(state='PROGRESS', meta={'percent': percent, 'step': step})


@app.task(
    bind=True,
    name='gvsigol_project_package.tasks.export_project_task',
    soft_time_limit=EXPORT_SOFT_LIMIT,
    time_limit=EXPORT_SOFT_LIMIT + _HARD_LIMIT_MARGIN,
)
def export_project_task(self, export_job_id, pid, export_options, username):
    """
    Build a project package ZIP asynchronously.

    Saves the result to MEDIA_ROOT/restricted/project_packages/exports/<job_id>.zip
    and updates the ProjectPackageExportJob record accordingly.
    """
    from gvsigol_core.models import Project
    from gvsigol_core.project_package.activity_log import (
        OUTCOME_CANCELLED, OUTCOME_TIMEOUT, record_export_activity, record_export_failure,
    )
    from gvsigol_core.project_package.export_service import build_project_zip
    from gvsigol_core.models import ProjectPackageExportJob

    job = ProjectPackageExportJob.objects.get(pk=export_job_id)
    # Cancelado antes de empezar (o ya terminado): no se hace nada.
    started = ProjectPackageExportJob.objects.filter(
        pk=export_job_id, status=ProjectPackageExportJob.ST_PENDING,
    ).update(status=ProjectPackageExportJob.ST_RUNNING, celery_task_id=self.request.id)
    if not started:
        logger.info('export_project_task: job %s is not pending (%s); skipping', export_job_id, job.status)
        return

    def _cancel_requested():
        opts = ProjectPackageExportJob.objects.filter(pk=export_job_id).values_list(
            'export_options_json', flat=True,
        ).first()
        return isinstance(opts, dict) and bool(opts.get('cancel_requested'))

    # Todo lo que puede fallar va dentro del try: si no, el trabajo se quedaba
    # «en curso» para siempre (p. ej. sin permiso para crear la carpeta de exportación).
    zip_path = ''
    t0 = time.time()
    try:
        _progress(self, 5, 'starting')
        zip_path = os.path.join(_export_zip_dir(), '%s.zip' % str(export_job_id))
        project = Project.objects.get(pk=int(pid))
        _progress(self, 15, 'building_zip')

        def _export_cb(pct, step):
            if _cancel_requested():
                raise ExportCancelled()
            _progress(self, pct, step)

        # El ZIP se escribe directamente en disco (no se construye en memoria).
        _path, fname, export_log_lines = build_project_zip(
            project, export_options=export_options, progress_cb=_export_cb, dest_path=zip_path,
        )
        if _cancel_requested():
            raise ExportCancelled()
        _progress(self, 85, 'recording')

        import json as _json
        export_errors = []
        for raw in export_log_lines:
            try:
                row = _json.loads(raw) if isinstance(raw, str) else raw
            except Exception:
                continue
            if isinstance(row, dict) and row.get('export_error'):
                export_errors.append({'layer': row.get('layer', ''), 'error': str(row['export_error'])})

        _progress(self, 95, 'finishing')
        # Solo si sigue en curso: una cancelación de última hora no se pisa.
        done = ProjectPackageExportJob.objects.filter(
            pk=export_job_id, status=ProjectPackageExportJob.ST_RUNNING,
        ).update(
            status=ProjectPackageExportJob.ST_DONE,
            zip_path=zip_path,
            zip_filename=fname,
            summary_json={
                'status': 'partial' if export_errors else 'ok',
                'export_errors': export_errors,
                'report_lines': list(export_log_lines),
            },
        )
        if not done and os.path.isfile(zip_path):
            os.remove(zip_path)
        # Al historial solo cuando de verdad ha terminado (una cancelación de
        # última hora la registra quien la hizo, como cancelada).
        if done:
            try:
                record_export_activity(
                    username, project, export_options, report_lines=export_log_lines,
                    export_job_id=export_job_id, duration_s=time.time() - t0,
                    zip_size=os.path.getsize(zip_path) if os.path.isfile(zip_path) else None,
                )
            except Exception:
                logger.exception('export_project_task: record_export_activity failed')
        logger.info('export_project_task: done for project %s -> %s', pid, zip_path)

    except BaseException as exc:
        cancelled = isinstance(exc, ExportCancelled)
        timed_out = isinstance(exc, SoftTimeLimitExceeded)
        if not cancelled:
            logger.exception('export_project_task: failed for project %s', pid)
        if zip_path and os.path.isfile(zip_path):
            try:
                os.remove(zip_path)
            except OSError:
                pass
        if cancelled:
            error = 'Cancelled by user'
        elif timed_out:
            error = 'Time limit exceeded (%d s)' % EXPORT_SOFT_LIMIT
        else:
            error = str(exc) or exc.__class__.__name__
        ProjectPackageExportJob.objects.filter(pk=export_job_id).update(
            status=ProjectPackageExportJob.ST_FAILED,
            summary_json={'status': 'failed', 'error': error, 'cancelled': cancelled},
        )
        try:
            job.refresh_from_db()
            outcome = OUTCOME_CANCELLED if cancelled else (OUTCOME_TIMEOUT if timed_out else '')
            record_export_failure(job, error, outcome=outcome, duration_s=time.time() - t0)
        except Exception:
            logger.exception('export_project_task: record_export_failure failed')
        if not isinstance(exc, Exception):
            raise


@app.task(bind=True, name='gvsigol_project_package.tasks.preflight_import_task')
def preflight_import_task(self, import_job_id):
    """Extrae y valida el paquete subido fuera de la petición web.

    Con paquetes grandes, descomprimir y comprobar las sumas de cada fichero
    dentro de la petición HTTP daba timeouts. El asistente espera a que esta
    tarea deje el trabajo en preflight_ok o failed.
    """
    from gvsigol_core.models import ProjectPackageImportJob
    from gvsigol_core.project_package.import_service import preflight_job

    job = ProjectPackageImportJob.objects.get(pk=import_job_id)
    if job.status != ProjectPackageImportJob.ST_DRAFT:
        return
    try:
        result = preflight_job(job)
    except Exception as exc:
        logger.exception('preflight_import_task: failed for job %s', import_job_id)
        result = {'ok': False, 'errors': ['preflight_error:%s' % exc]}
    if not result.get('ok'):
        job.refresh_from_db()
        job.status = ProjectPackageImportJob.ST_FAILED
        job.summary_json = {
            'status': 'failed',
            'stage': 'preflight',
            'error': ', '.join(str(e) for e in result.get('errors') or []),
            'errors': [str(e) for e in result.get('errors') or []],
        }
        job.save(update_fields=['status', 'summary_json'])
        # El paquete no es válido: no hace falta conservar nada de él.
        from gvsigol_core.project_package.activity_log import OUTCOME_INVALID, record_failed_import_activity
        from gvsigol_core.project_package.cleanup import remove_job_files

        remove_job_files(job, keep_zip=False)
        try:
            record_failed_import_activity(job, job.summary_json.get('error'), outcome=OUTCOME_INVALID)
        except Exception:
            logger.exception('preflight_import_task: record_failed_import_activity failed')


@app.task(
    bind=True,
    name='gvsigol_project_package.tasks.import_project_task',
    soft_time_limit=IMPORT_SOFT_LIMIT,
    time_limit=IMPORT_SOFT_LIMIT + _HARD_LIMIT_MARGIN,
)
def import_project_task(self, import_job_id):
    """
    Commit an import job asynchronously.

    The ImportJob must already have wizard_json populated (done by the wizard view
    before firing this task).
    """
    from gvsigol_core.project_package.activity_log import (
        OUTCOME_CANCELLED, OUTCOME_TIMEOUT, annotate_import_activity, record_failed_import_activity,
    )
    from gvsigol_core.project_package.cleanup import remove_job_files
    from gvsigol_core.project_package.import_service import commit_job
    from gvsigol_core.models import ProjectPackageImportJob

    job = ProjectPackageImportJob.objects.get(pk=import_job_id)
    if job.status != ProjectPackageImportJob.ST_RUNNING:
        logger.info('import_project_task: job %s is not running (%s); skipping', import_job_id, job.status)
        return
    # started_at: el trabajo ya está en un worker (antes podía estar esperando en
    # la cola); con él, reap_stale_jobs distingue un trabajo encolado de uno muerto.
    t0 = time.time()
    job.celery_task_id = self.request.id
    job.summary_json = {'started_at': timezone.now().isoformat()}
    job.save(update_fields=['celery_task_id', 'summary_json'])
    _progress(self, 5, 'starting')

    try:
        _progress(self, 15, 'importing')

        def _import_cb(pct, step):
            _progress(self, pct, step)

        project = commit_job(job, job.created_by, progress_cb=_import_cb)
        # record_import_activity is already called inside commit_job — do NOT call it again here
        _progress(self, 95, 'finishing')
        logger.info('import_project_task: committed job %s -> project %s', import_job_id, project.id if project else None)
        # Importado: el ZIP y la carpeta de trabajo ya no hacen falta.
        job.refresh_from_db()
        remove_job_files(job, keep_zip=False)
        try:
            annotate_import_activity(job.id, duration_s=int(time.time() - t0))
        except Exception:
            logger.exception('import_project_task: annotate_import_activity failed')
    except BaseException as exc:
        logger.exception('import_project_task: failed for job %s', import_job_id)
        if isinstance(exc, SoftTimeLimitExceeded):
            message = 'Time limit exceeded (%d s)' % IMPORT_SOFT_LIMIT
        else:
            message = str(exc) or exc.__class__.__name__
        # Fallos antes de que commit_job pudiera marcar el trabajo (servidor
        # inexistente, project.json ilegible...) lo dejaban en «running» para siempre.
        ProjectPackageImportJob.objects.filter(
            pk=import_job_id, status=ProjectPackageImportJob.ST_RUNNING,
        ).update(status=ProjectPackageImportJob.ST_FAILED)
        try:
            job.refresh_from_db()
            wiz = job.wizard_json if isinstance(job.wizard_json, dict) else {}
            if isinstance(exc, SoftTimeLimitExceeded):
                outcome = OUTCOME_TIMEOUT
            elif wiz.get('cancel_requested'):
                outcome = OUTCOME_CANCELLED
            else:
                outcome = None
            record_failed_import_activity(job, message, outcome=outcome, duration_s=time.time() - t0)
        except Exception:
            logger.exception('import_project_task: record_failed_import_activity also failed')
        if not isinstance(exc, Exception):
            raise


@app.task(bind=True, name='gvsigol_project_package.tasks.purge_project_package_files')
def purge_project_package_files(self):
    """Tarea diaria: borra ZIPs y carpetas de trabajo de importaciones antiguas."""
    from gvsigol_core.project_package.activity_log import reap_stale_jobs
    from gvsigol_core.project_package.cleanup import purge_import_files

    try:
        reap_stale_jobs(force=True)
    except Exception:
        logger.exception('purge_project_package_files: reap_stale_jobs failed')
    purge_import_files()
