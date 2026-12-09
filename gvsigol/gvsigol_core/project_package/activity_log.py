# -*- coding: utf-8 -*-
"""Historial de importaciones y exportaciones de paquetes de proyecto.

Cada operación deja una fila en ProjectPackageActivityLog, también las que
fallan, se cancelan, se interrumpen o traen un paquete no válido. El estado de
la fila es ok / partial / failed; el detalle de un fallo va en summary_json
('outcome', 'error'), así no hace falta migración.
"""
import logging
import os
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from gvsigol_core.models import ProjectPackageActivityLog, ProjectPackageImportJob
from gvsigol_core.project_package.report_summary import summarize_import_report

LOG = logging.getLogger('gvsigol_celery')

# Filas por página en la pantalla de informes.
RECENT_ACTIVITY_LIMIT = 20
DEFAULT_ACTIVITY_KEEP = 500

# Motivo de un fallo (summary_json['outcome']).
OUTCOME_CANCELLED = 'cancelled'
OUTCOME_INTERRUPTED = 'interrupted'
OUTCOME_INVALID = 'invalid'
OUTCOME_TIMEOUT = 'timeout'

# Un trabajo en marcha cuya tarea ya no está en ningún worker se da por
# interrumpido pasado este margen (evita carreras justo al arrancar).
_REAP_GRACE = timedelta(minutes=5)
_REAP_THROTTLE_SECONDS = 60


def activity_keep():
    """Operaciones que se conservan en el historial (las más recientes)."""
    try:
        return max(RECENT_ACTIVITY_LIMIT, int(getattr(settings, 'GVSIGOL_PROJECT_PACKAGE_ACTIVITY_KEEP', DEFAULT_ACTIVITY_KEEP)))
    except (TypeError, ValueError):
        return DEFAULT_ACTIVITY_KEEP


def _delete_export_jobs(export_job_ids):
    """Borra los trabajos de exportación indicados y sus ZIP."""
    from gvsigol_core.models import ProjectPackageExportJob

    for ej_id in export_job_ids:
        try:
            ej = ProjectPackageExportJob.objects.get(pk=ej_id)
        except Exception:  # no existe o el id guardado no es un UUID válido
            continue
        if ej.status in (ProjectPackageExportJob.ST_PENDING, ProjectPackageExportJob.ST_RUNNING):
            continue
        try:
            if ej.zip_path and os.path.isfile(ej.zip_path):
                os.remove(ej.zip_path)
                LOG.info('Deleted export ZIP %s', ej.zip_path)
            ej.delete()
        except Exception as exc:
            LOG.warning('Could not clean up export job %s: %s', ej_id, exc)


def _export_job_ids(entries):
    ids = []
    for entry in entries.filter(operation=ProjectPackageActivityLog.OP_EXPORT):
        ej_id = (entry.summary_json or {}).get('export_job_id')
        if ej_id:
            ids.append(ej_id)
    return ids


def _purge_old_activity():
    """Conserva solo las activity_keep() operaciones más recientes.

    Con las filas que salen se borran también sus trabajos de exportación y ZIP.
    """
    keep = activity_keep()
    all_ids = list(
        ProjectPackageActivityLog.objects.order_by('-created_at').values_list('id', flat=True)
    )
    if len(all_ids) <= keep:
        return
    old_entries = ProjectPackageActivityLog.objects.exclude(pk__in=set(all_ids[:keep]))
    export_job_ids = _export_job_ids(old_entries)
    old_entries.delete()
    _delete_export_jobs(export_job_ids)


# ── Registro ─────────────────────────────────────────────────────────────────

def _import_project_name(job, project=None):
    if project:
        return (project.title or project.name or '')[:200]
    if job.manifest_json:
        return (job.manifest_json.get('source_project_name') or '')[:200]
    return ''


def record_import_activity(job, project=None):
    """Persist import outcome for the activity log."""
    # Los textos del resumen salen en el idioma del worker; la vista lo vuelve a
    # calcular en el del usuario. Aquí interesan los contadores y el estado.
    summary = summarize_import_report(job.report_json)
    if project:
        job.result_project_id = project.id
    job.summary_json = summary
    job.save(update_fields=['result_project_id', 'summary_json'])

    status = ProjectPackageActivityLog.ST_FAILED
    if job.status == ProjectPackageImportJob.ST_COMMITTED:
        status = (
            ProjectPackageActivityLog.ST_PARTIAL
            if summary.get('status') == 'partial'
            else ProjectPackageActivityLog.ST_OK
        )

    _upsert_import_entry(job, status, summary, project_id=project.id if project else job.result_project_id,
                         project_name=_import_project_name(job, project))


def _upsert_import_entry(job, status, summary, project_id=None, project_name=''):
    """Una sola fila por importación: si ya existe, se actualiza."""
    entry = ProjectPackageActivityLog.objects.filter(
        operation=ProjectPackageActivityLog.OP_IMPORT, import_job_id=job.id,
    ).first()
    if entry is not None:
        merged = dict(entry.summary_json or {})
        merged.update(summary)
        entry.status = status
        entry.summary_json = merged
        if project_id:
            entry.project_id = project_id
        if project_name and not entry.project_name:
            entry.project_name = project_name
        entry.save(update_fields=['status', 'summary_json', 'project_id', 'project_name'])
        return entry
    entry = ProjectPackageActivityLog.objects.create(
        operation=ProjectPackageActivityLog.OP_IMPORT,
        status=status,
        created_by=job.created_by or '',
        project_id=project_id,
        project_name=project_name or '',
        import_job_id=job.id,
        summary_json=summary,
    )
    _purge_old_activity()
    return entry


def record_failed_import_activity(job, error_message=None, outcome=None, duration_s=None):
    """Registra una importación fallida, cancelada, interrumpida o con paquete no válido."""
    summary = summarize_import_report(job.report_json) if job.report_json else {}
    previous = job.summary_json if isinstance(job.summary_json, dict) else {}
    for key in ('stage', 'errors', 'cancelled'):
        if key in previous and key not in summary:
            summary[key] = previous[key]
    if error_message:
        summary.setdefault('errors', [])
        if str(error_message) not in summary['errors']:
            summary['errors'].append(str(error_message))
        summary['error'] = str(error_message)[:1000]
    summary['status'] = 'failed'
    if outcome:
        summary['outcome'] = outcome
    elif previous.get('cancelled'):
        summary['outcome'] = OUTCOME_CANCELLED
    if duration_s is not None:
        summary['duration_s'] = int(duration_s)
    job.summary_json = summary
    job.save(update_fields=['summary_json'])
    return _upsert_import_entry(job, ProjectPackageActivityLog.ST_FAILED, summary,
                                project_id=job.result_project_id, project_name=_import_project_name(job))


def annotate_import_activity(job_id, **extra):
    """Añade datos (duración...) a la fila de una importación ya registrada."""
    entry = ProjectPackageActivityLog.objects.filter(
        operation=ProjectPackageActivityLog.OP_IMPORT, import_job_id=job_id,
    ).first()
    if entry is None:
        return
    summary = dict(entry.summary_json or {})
    summary.update(extra)
    entry.summary_json = summary
    entry.save(update_fields=['summary_json'])


def _count_export_layers(rows):
    return len({r['layer'] for r in rows if isinstance(r, dict) and r.get('layer')})


def record_export_activity(username, project, export_options=None, report_lines=None, export_job_id=None,
                           duration_s=None, zip_size=None):
    """Log a package export, marking it partial when any layer failed."""
    import json as _json
    export_options = export_options or {}
    lines = list(report_lines) if report_lines is not None else []

    parsed = []
    for raw in lines:
        try:
            parsed.append(_json.loads(raw) if isinstance(raw, str) else raw)
        except Exception:
            continue
    export_errors = [
        {'layer': row.get('layer', ''), 'error': str(row['export_error'])}
        for row in parsed if isinstance(row, dict) and row.get('export_error')
    ]

    summary = {
        'status': 'partial' if export_errors else 'ok',
        'export_permissions': bool(export_options.get('export_permissions')),
        'layer_vector_modes': export_options.get('layer_vector_modes') or {},
        'report_lines': lines,
        'export_errors': export_errors,
        'layer_count': _count_export_layers(parsed),
    }
    if export_job_id:
        summary['export_job_id'] = str(export_job_id)
    if duration_s is not None:
        summary['duration_s'] = int(duration_s)
    if zip_size is not None:
        summary['zip_size'] = int(zip_size)
    ProjectPackageActivityLog.objects.create(
        operation=ProjectPackageActivityLog.OP_EXPORT,
        status=ProjectPackageActivityLog.ST_PARTIAL if export_errors else ProjectPackageActivityLog.ST_OK,
        created_by=username or '',
        project_id=project.id,
        project_name=(project.title or project.name)[:200],
        summary_json=summary,
    )
    _purge_old_activity()


def record_export_failure(job, error, outcome=None, duration_s=None):
    """Registra una exportación fallida, cancelada o interrumpida (una sola vez por trabajo)."""
    if ProjectPackageActivityLog.objects.filter(
        operation=ProjectPackageActivityLog.OP_EXPORT, summary_json__export_job_id=str(job.id),
    ).exists():
        return None
    summary = {
        'status': 'failed',
        'export_job_id': str(job.id),
        'error': str(error or '')[:1000],
        'outcome': outcome or '',
    }
    if duration_s is not None:
        summary['duration_s'] = int(duration_s)
    entry = ProjectPackageActivityLog.objects.create(
        operation=ProjectPackageActivityLog.OP_EXPORT,
        status=ProjectPackageActivityLog.ST_FAILED,
        created_by=job.created_by or '',
        project_id=job.project_id,
        project_name=(job.project_name or '')[:200],
        summary_json=summary,
    )
    _purge_old_activity()
    return entry


# ── Trabajos colgados ────────────────────────────────────────────────────────

def _active_task_ids():
    """Ids de las tareas que están ejecutando o tienen reservadas los workers.

    None si ningún worker responde (no se puede saber qué sigue vivo).
    """
    from gvsigol.celery import app

    inspector = app.control.inspect(timeout=1.0)
    active = inspector.active()
    if active is None:
        return None
    ids = set()
    for tasks in active.values():
        ids.update(t.get('id') for t in tasks or [])
    reserved = inspector.reserved() or {}
    for tasks in reserved.values():
        ids.update(t.get('id') for t in tasks or [])
    ids.discard(None)
    return ids


def reap_stale_jobs(force=False, now=None, active_ids_fn=None):
    """Marca como interrumpidos los trabajos «en curso» que ya no están en ningún worker.

    Pasa cuando se reinicia Celery o se mata el proceso a mitad: el trabajo se
    quedaba «en curso» para siempre y nunca llegaba al historial. Se ejecuta
    desde la pantalla de informes (como mucho una vez por minuto) y en la
    limpieza diaria. Devuelve el número de trabajos marcados.
    """
    from django.core.cache import cache

    from gvsigol_core.models import ProjectPackageExportJob as EJ
    from gvsigol_core.project_package.tasks import (
        EXPORT_SOFT_LIMIT, IMPORT_SOFT_LIMIT, _HARD_LIMIT_MARGIN,
    )

    if not force and not cache.add('gvsigol_pp_reap_stale_jobs', 1, _REAP_THROTTLE_SECONDS):
        return 0
    now = now or timezone.now()
    export_dead_after = now - timedelta(seconds=EXPORT_SOFT_LIMIT + _HARD_LIMIT_MARGIN) - _REAP_GRACE
    import_dead_after = now - timedelta(seconds=IMPORT_SOFT_LIMIT + _HARD_LIMIT_MARGIN) - _REAP_GRACE

    running_exports = list(EJ.objects.filter(status=EJ.ST_RUNNING, created_at__lt=now - _REAP_GRACE))
    old_pending_exports = list(EJ.objects.filter(status=EJ.ST_PENDING, created_at__lt=export_dead_after))
    running_imports = list(ProjectPackageImportJob.objects.filter(
        status=ProjectPackageImportJob.ST_RUNNING, created_at__lt=now - _REAP_GRACE,
    ))
    if not (running_exports or old_pending_exports or running_imports):
        return 0

    active_ids = None
    if running_exports or running_imports:
        try:
            active_ids = (active_ids_fn or _active_task_ids)()
        except Exception:
            LOG.warning('reap_stale_jobs: could not inspect Celery workers', exc_info=True)

    def _dead(task_id, created_at, dead_after, started=True):
        # Pasado el límite duro, Celery ya lo habría matado: está muerto seguro.
        if created_at < dead_after:
            return True
        if active_ids is None or not started:
            return False
        return task_id not in active_ids

    reaped = 0
    for job in running_exports + old_pending_exports:
        if not _dead(job.celery_task_id, job.created_at, export_dead_after, started=job.status == EJ.ST_RUNNING):
            continue
        changed = EJ.objects.filter(pk=job.pk, status=job.status).update(
            status=EJ.ST_FAILED,
            summary_json={'status': 'failed', 'error': 'Interrupted', 'outcome': OUTCOME_INTERRUPTED},
        )
        if not changed:
            continue
        if job.zip_path and os.path.isfile(job.zip_path):
            try:
                os.remove(job.zip_path)
            except OSError:
                pass
        record_export_failure(job, 'Interrupted', outcome=OUTCOME_INTERRUPTED)
        reaped += 1

    for job in running_imports:
        # La tarea de importación anota started_at al arrancar; antes de eso el
        # trabajo puede estar esperando en la cola y no se puede saber si sigue.
        started = bool((job.summary_json or {}).get('started_at')) if isinstance(job.summary_json, dict) else False
        if not _dead(job.celery_task_id, job.created_at, import_dead_after, started=started):
            continue
        changed = ProjectPackageImportJob.objects.filter(
            pk=job.pk, status=ProjectPackageImportJob.ST_RUNNING,
        ).update(status=ProjectPackageImportJob.ST_FAILED)
        if not changed:
            continue
        job.refresh_from_db()
        record_failed_import_activity(job, 'Interrupted', outcome=OUTCOME_INTERRUPTED)
        reaped += 1
    if reaped:
        LOG.warning('reap_stale_jobs: %d interrupted package job(s) marked as failed', reaped)
    return reaped


# ── Consulta y presentación ──────────────────────────────────────────────────

def recent_package_activity(limit=RECENT_ACTIVITY_LIMIT, username=None):
    """Last N import/export operations, optionally filtered by user."""
    qs = ProjectPackageActivityLog.objects.all().order_by('-created_at')
    if username:
        qs = qs.filter(created_by=username)
    return list(qs[:limit])


def activity_queryset(user, operation=None, problems=False, query=None):
    """Historial visible para el usuario: el suyo, o todo si es superusuario."""
    qs = ProjectPackageActivityLog.objects.all().order_by('-created_at')
    if not user.is_superuser:
        qs = qs.filter(created_by=user.username)
    if operation in (ProjectPackageActivityLog.OP_IMPORT, ProjectPackageActivityLog.OP_EXPORT):
        qs = qs.filter(operation=operation)
    if problems:
        qs = qs.filter(status__in=[ProjectPackageActivityLog.ST_FAILED, ProjectPackageActivityLog.ST_PARTIAL])
    query = (query or '').strip()
    if query:
        qs = qs.filter(Q(project_name__icontains=query) | Q(created_by__icontains=query))
    return qs


def clear_failed_activity(user):
    """Borra del historial las operaciones fallidas visibles para el usuario.

    No toca proyectos ni capas: solo las filas del historial, los trabajos
    fallidos asociados y los ficheros que quedaran de ellos. Devuelve cuántas filas.
    """
    from gvsigol_core.project_package.cleanup import remove_job_files

    entries = activity_queryset(user).filter(status=ProjectPackageActivityLog.ST_FAILED)
    export_job_ids = _export_job_ids(entries)
    import_job_ids = [e for e in entries.values_list('import_job_id', flat=True) if e]
    count = entries.count()
    entries.delete()
    _delete_export_jobs(export_job_ids)
    for job in ProjectPackageImportJob.objects.filter(pk__in=import_job_ids, status=ProjectPackageImportJob.ST_FAILED):
        try:
            remove_job_files(job, keep_zip=False)
            job.delete()
        except Exception:
            LOG.warning('clear_failed_activity: could not delete import job %s', job.pk, exc_info=True)
    return count


def failure_outcome(summary):
    """Tipo de fallo de una fila: cancelled / interrupted / invalid / timeout / ''."""
    summary = summary or {}
    outcome = summary.get('outcome') or ''
    if outcome:
        return outcome
    error = str(summary.get('error') or '')
    if summary.get('cancelled') or error == 'Cancelled by user':
        return OUTCOME_CANCELLED
    if summary.get('stage') == 'preflight':
        return OUTCOME_INVALID
    if error.startswith('Time limit exceeded'):
        return OUTCOME_TIMEOUT
    return ''


def failure_reason(summary):
    """Motivo legible de un fallo, en el idioma de la petición."""
    from django.utils.translation import gettext as _

    summary = summary or {}
    outcome = failure_outcome(summary)
    if outcome == OUTCOME_CANCELLED:
        return _('Cancelled by the user. Nothing was left half done.')
    if outcome == OUTCOME_INTERRUPTED:
        return _('The process stopped before finishing (for example, the server was restarted).')
    if outcome == OUTCOME_TIMEOUT:
        return _('It exceeded the maximum time allowed.')
    errors = [str(e) for e in (summary.get('errors') or []) if e]
    error = str(summary.get('error') or (errors[0] if errors else ''))
    return humanize_error(error)


def humanize_error(error):
    from django.utils.translation import gettext as _

    error = (error or '').strip()
    if not error:
        return ''
    code, _sep, detail = error.partition(':')
    if 'Permission denied' in error:
        return _('The server could not write to the package folder (file permissions).')
    if code == 'zip_missing':
        return _('The uploaded file was not found on the server.')
    if code == 'invalid_zip':
        return _('The file is not a valid ZIP package.')
    if code == 'unsupported_version':
        return _('Unsupported package format version (%s).') % detail.strip()
    if code == 'unsafe_package':
        return _('The package contains unsafe paths or files and was rejected.')
    if code in ('manifest_read', 'project_json_read'):
        return _('The package is damaged: its contents could not be read.')
    if code == 'preflight_error':
        error = detail.strip() or error
    if error.startswith('Time limit exceeded'):
        return _('It exceeded the maximum time allowed.')
    return error if len(error) <= 200 else error[:197] + '…'


def _row_from_activity(entry):
    summ = entry.summary_json or {}
    has_export_lines = (
        entry.operation == ProjectPackageActivityLog.OP_EXPORT
        and 'report_lines' in summ
    )
    return {
        'created_at': entry.created_at,
        'operation': entry.operation,
        'status': entry.status,
        'project_name': entry.project_name,
        'created_by': entry.created_by,
        'summary': summ,
        'import_job_id': entry.import_job_id,
        'project_id': entry.project_id,
        'activity_log_id': entry.pk,
        'has_report': (
            (entry.operation == ProjectPackageActivityLog.OP_IMPORT and bool(entry.import_job_id))
            or has_export_lines
        ),
    }


def _row_from_import_job(job):
    summary = job.summary_json or summarize_import_report(job.report_json)
    if job.status == ProjectPackageImportJob.ST_FAILED:
        status = ProjectPackageActivityLog.ST_FAILED
    elif summary.get('status') == 'partial':
        status = ProjectPackageActivityLog.ST_PARTIAL
    else:
        status = ProjectPackageActivityLog.ST_OK
    project_name = ''
    if job.manifest_json:
        project_name = (job.manifest_json.get('source_project_name') or '')[:200]
    return {
        'created_at': job.created_at,
        'operation': ProjectPackageActivityLog.OP_IMPORT,
        'status': status,
        'project_name': project_name,
        'created_by': job.created_by or '',
        'summary': summary,
        'import_job_id': job.id,
        'project_id': job.result_project_id,
        'activity_log_id': None,
        'has_report': True,
    }


def get_package_report_rows(limit=RECENT_ACTIVITY_LIMIT, username=None):
    """
    Rows for templates: activity log when available, else recent import jobs.
    """
    try:
        activities = recent_package_activity(limit=limit, username=username)
        if activities:
            return [_row_from_activity(e) for e in activities]
    except Exception:
        pass

    qs = ProjectPackageImportJob.objects.filter(
        status__in=(
            ProjectPackageImportJob.ST_COMMITTED,
            ProjectPackageImportJob.ST_FAILED,
        ),
    ).order_by('-created_at')
    if username:
        qs = qs.filter(created_by=username)
    return [_row_from_import_job(j) for j in qs[:limit]]


def format_duration(seconds):
    """1 min 20 s, 45 s, 2 h 5 min (unidades del SI, iguales en todos los idiomas)."""
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return ''
    if total < 60:
        return '%d s' % max(total, 0)
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return '%d min %d s' % (minutes, secs) if secs else '%d min' % minutes
    hours, minutes = divmod(minutes, 60)
    return '%d h %d min' % (hours, minutes) if minutes else '%d h' % hours


def _time_ago(value):
    from django.utils.timesince import timesince
    from django.utils.translation import pgettext

    try:
        delta = timesince(value, depth=1)
    except TypeError:  # Django sin el parámetro depth
        delta = timesince(value).split(',')[0]
    return pgettext('package report', '%(time)s ago') % {'time': delta}


def _row_facts(row):
    """Datos secundarios de la fila (capas, tamaño, contadores...), ya traducidos."""
    from django.template.defaultfilters import date as date_filter, filesizeformat
    from django.utils.translation import npgettext, pgettext

    facts = []

    def add(text, warn=False):
        facts.append({'text': text, 'warn': warn})

    if row['operation'] == ProjectPackageActivityLog.OP_EXPORT:
        if row.get('layer_count'):
            n = row['layer_count']
            add(npgettext('package report', '%(n)s layer', '%(n)s layers', n) % {'n': n})
        if row.get('zip_size'):
            add(filesizeformat(row['zip_size']))
        if row.get('error_count'):
            n = row['error_count']
            add(npgettext('package report', '%(n)s layer with errors', '%(n)s layers with errors', n) % {'n': n}, True)
    else:
        for key, singular, plural, warn in (
            ('created_count', '%(n)s layer created', '%(n)s layers created', False),
            ('reused_count', '%(n)s reused', '%(n)s reused', False),
            ('skipped_count', '%(n)s skipped', '%(n)s skipped', True),
            ('attention_count', '%(n)s to review', '%(n)s to review', True),
        ):
            n = row.get(key) or 0
            if n:
                add(npgettext('package report', singular, plural, n) % {'n': n}, warn)
    if row.get('duration_s') is not None:
        add(format_duration(row['duration_s']))
    if row.get('available_until'):
        add(pgettext('package report', 'Available until %(date)s') % {
            'date': date_filter(row['available_until'], 'd/m/Y')})
    elif row.get('expired'):
        add(pgettext('package report', 'Download expired'))
    return facts


def decorate_rows(entries, retention_days=None):
    """Filas del historial listas para la plantilla (una consulta por tipo, no por fila)."""
    from gvsigol_core.models import Project, ProjectPackageExportJob
    from gvsigol_core.project_package.report_summary import report_rows

    rows = [_row_from_activity(e) for e in entries]
    export_ids = [r['summary'].get('export_job_id') for r in rows if r['summary'].get('export_job_id')]
    export_jobs = {}
    if export_ids:
        try:
            export_jobs = {str(j.pk): j for j in ProjectPackageExportJob.objects.filter(pk__in=export_ids)}
        except Exception:
            export_jobs = {}
    # El informe de una importación sale de su trabajo: si ya no existe (borrado
    # a mano o por una prueba deshecha), la fila no debe enlazar a un 404.
    import_ids = [r['import_job_id'] for r in rows if r['import_job_id']]
    existing_imports = set(
        str(pk) for pk in ProjectPackageImportJob.objects.filter(pk__in=import_ids).values_list('pk', flat=True)
    ) if import_ids else set()
    for row in rows:
        if row['import_job_id'] and str(row['import_job_id']) not in existing_imports:
            row['has_report'] = False
    project_ids = {r['project_id'] for r in rows if r['project_id']}
    existing_projects = set(Project.objects.filter(pk__in=project_ids).values_list('pk', flat=True)) if project_ids else set()

    for row in rows:
        summary = row['summary']
        row['job_ref'] = str(summary.get('export_job_id') or row['import_job_id'] or '')
        row['project_exists'] = row['project_id'] in existing_projects
        row['outcome'] = failure_outcome(summary) if row['status'] == ProjectPackageActivityLog.ST_FAILED else ''
        row['reason'] = failure_reason(summary) if row['status'] == ProjectPackageActivityLog.ST_FAILED else ''
        row['duration_s'] = summary.get('duration_s')
        if row['operation'] == ProjectPackageActivityLog.OP_EXPORT:
            row['layer_count'] = summary.get('layer_count')
            row['zip_size'] = summary.get('zip_size')
            row['error_count'] = len(summary.get('export_errors') or [])
            ej = export_jobs.get(str(summary.get('export_job_id') or ''))
            row['download_url'] = None
            row['expired'] = False
            if ej is not None and ej.status == ProjectPackageExportJob.ST_DONE:
                if ej.zip_path and os.path.isfile(ej.zip_path):
                    from django.urls import reverse

                    row['download_url'] = reverse('export_job_download', kwargs={'job_id': ej.pk})
                    row['zip_filename'] = ej.zip_filename
                    if row['zip_size'] is None:
                        try:
                            row['zip_size'] = os.path.getsize(ej.zip_path)
                        except OSError:
                            pass
                    if retention_days:
                        row['available_until'] = ej.created_at + timedelta(days=retention_days)
                else:
                    row['expired'] = True
            elif row['status'] != ProjectPackageActivityLog.ST_FAILED:
                row['expired'] = True
        else:
            counts = summary.get('counts') or {}
            row['created_count'] = counts.get('imported') or 0
            row['reused_count'] = counts.get('reused') or 0
            row['skipped_count'] = counts.get('skipped') or 0
            row['attention_count'] = 0
            if row['status'] != ProjectPackageActivityLog.ST_FAILED:
                try:
                    row['attention_count'] = sum(1 for r in report_rows(summary) if r.get('attention'))
                except Exception:
                    pass
    for row in rows:
        row['ago'] = _time_ago(row['created_at'])
        row['facts'] = _row_facts(row)
    return rows
