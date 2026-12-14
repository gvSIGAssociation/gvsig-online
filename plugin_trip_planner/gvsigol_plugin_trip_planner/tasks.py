import logging
import os
import signal
import socket
import subprocess
import time
from datetime import timedelta

from django.utils import timezone
from django_celery_beat.models import CrontabSchedule, PeriodicTask

from gvsigol import settings
from gvsigol.celery import app as celery_app
from gvsigol_plugin_trip_planner.settings import GTFS_SCRIPT, GTFS_SCRIPT_TIMEOUT, OTP_BUILD_XMX

from . import gtfs_files
from .models import GTFSProvider, GTFSstatus
from .utils import download_file, download_file_if_newer

logger = logging.getLogger(__name__)

REFRESH_TASK_NAME = 'gvsigol_plugin_trip_planner.trip_planner_refresh'
REFRESH_TASK = 'gvsigol_plugin_trip_planner.tasks.cron_trip_planner_refresh'
MAX_LOG = 8000  # characters of script output kept in GTFSstatus.message

# Status values (shown translated in gtfs_provider_list.html)
ST_RUNNING = 'Running'
ST_REBUILT = 'Success'
ST_UNCHANGED = 'Unchanged'
ST_NO_PROVIDERS = 'NoProviders'
ST_ERROR = 'Error'
ST_QUEUED = 'Queued'  # "Update now" pressed, waiting for a Celery worker
QUEUED_TIMEOUT = timedelta(minutes=5)  # after that the page warns that no worker took it


@celery_app.on_after_finalize.connect
def setup_periodic_tasks(sender, **kwargs):
    if not PeriodicTask.objects.filter(name=REFRESH_TASK_NAME).exists():
        # si no se ha programado la tarea, la programamos para ejecutarse todos los días a las 00:01
        schedule, _ = CrontabSchedule.objects.get_or_create(
            minute='01',
            hour='0',
            day_of_week='*',
            day_of_month='*',
            month_of_year='*'
        )
        PeriodicTask.objects.create(
            crontab=schedule,
            name=REFRESH_TASK_NAME,
            args='[0]',
            task=REFRESH_TASK,
        )


HEARTBEAT = 60  # seconds between "still running" marks while the update runs


def stale_after():
    """A 'Running' status without heartbeat for this long belongs to a dead run
    (worker restarted, node rebooted...)."""
    return timedelta(seconds=10 * 60)


def heartbeat():
    GTFSstatus.objects.filter(name='update', status=ST_RUNNING).update(updated=timezone.now())


def run_in_progress():
    return GTFSstatus.objects.filter(name='update', status=ST_RUNNING,
                                     updated__gt=timezone.now() - stale_after()).exists()


def mark_queued():
    """Called by "Update now" when the task is sent, so the page shows it at once."""
    GTFSstatus.objects.get_or_create(name='update')
    GTFSstatus.objects.filter(name='update').update(
        status=ST_QUEUED, updated=timezone.now(),
        message='Queued on node: {0}'.format(socket.gethostname()))


def claim_run(trigger='scheduled'):
    """Atomically mark the update as running. Returns False if another run (maybe on
    another node) is still in progress, so two nodes never update at the same time."""
    now = timezone.now()
    GTFSstatus.objects.get_or_create(name='update')
    running = GTFSstatus.objects.filter(name='update', status=ST_RUNNING,
                                        updated__gt=now - stale_after())
    if running.exists():
        return False
    return GTFSstatus.objects.filter(name='update').exclude(
        status=ST_RUNNING, updated__gt=now - stale_after()).update(
        status=ST_RUNNING, updated=now,
        message='Node: {0}\nTrigger: {1}\nStarted: {2}'.format(
            socket.gethostname(), trigger, timezone.localtime(now).strftime('%Y-%m-%d %H:%M:%S'))) > 0


LOG_HEAD = 2500   # characters kept from the start of a long log
LOG_TAIL = 6000   # and from the end
LOG_FILE = 'last_update.log'  # full log of the last update, in <base>/logs (downloadable)


def log_path():
    return os.path.join(gtfs_files.base_dir(), 'logs', LOG_FILE)


def summarize_log(message):
    """Short version of a long log for the page: the start, the script's own lines
    (INFO:/WARNING:/ERROR:, one block per router) from the middle, and the end."""
    if len(message) <= MAX_LOG:
        return message
    # cut on line boundaries
    h = message.rfind('\n', 0, LOG_HEAD)
    h = h + 1 if h > 0 else LOG_HEAD
    t = message.find('\n', len(message) - LOG_TAIL)
    t = t + 1 if 0 <= t < len(message) - 1 else len(message) - LOG_TAIL
    head, middle, tail = message[:h], message[h:t], message[t:]
    key = [l for l in middle.splitlines() if l.startswith(('INFO:', 'WARNING:', 'ERROR:'))]
    parts = [head.rstrip(), '[...]']
    if key:
        parts += key + ['[...]']
    parts.append(tail.lstrip())
    return '\n'.join(parts)


def _save_log(message):
    try:
        os.makedirs(os.path.dirname(log_path()), exist_ok=True)
        tmp = log_path() + '.tmp'
        with open(tmp, 'w') as f:
            f.write(message)
        os.replace(tmp, log_path())
    except OSError:
        logger.warning('Cannot write %s', log_path())


def set_status(status, message=''):
    statusModel, _ = GTFSstatus.objects.get_or_create(name='update')
    statusModel.status = status
    if message:
        _save_log(message)
    statusModel.message = summarize_log(message or '')
    statusModel.updated = timezone.now()
    statusModel.save()


def gtfs_dir():
    """Directory read by GTFS_SCRIPT (active providers only)."""
    return gtfs_files.staging_dir()


@celery_app.task
def cron_trip_planner_refresh(id, force=False, trigger='scheduled'):
    """Refresh the GTFS of the active providers and rebuild the graph (GTFS_SCRIPT) when
    the set of active GTFS files changed since the last successful build.
    force=True (manual "Update now") runs GTFS_SCRIPT anyway.
    trigger: 'scheduled' (celery beat) or 'manual' ("Update now"), shown in the page."""
    if not claim_run(trigger):
        logger.warning('Trip planner update already running, skipped on %s', socket.gethostname())
        return {'refresh': False, 'status': ST_RUNNING, 'skipped': True}
    logger.info('Actualizando Trip-Planner (force=%s)', force)

    try:
        providers = list(GTFSProvider.objects.filter(is_active=True).order_by('name'))
        if not providers:
            gtfs_files.sync_staging([])
            set_status(ST_NO_PROVIDERS)
            return {'refresh': False, 'status': ST_NO_PROVIDERS}

        log = ['Node: ' + socket.gethostname(), 'Trigger: ' + trigger]
        downloaded = []
        failed = []
        for p in providers:
            gtfs_files.migrate_legacy_file(p.id)
            if p.is_file:
                if not gtfs_files.has_source(p.id):
                    failed.append('{0} ({1})'.format(p.name, 'no file uploaded'))
                continue
            if not p.url:
                failed.append('{0} ({1})'.format(p.name, 'no URL'))
                continue
            src = gtfs_files.source_path(p.id)
            if os.path.exists(src):
                ok = download_file_if_newer(p.url, src)
            else:
                ok = download_file(p.url, src)
                if not ok:
                    failed.append('{0} ({1})'.format(p.name, p.url))
            heartbeat()
            if ok:
                downloaded.append(p.name)
                GTFSProvider.objects.filter(pk=p.pk).update(last_update=timezone.now())

        staged_ids = gtfs_files.sync_staging([p.id for p in providers])
        names = {p.id: p.name for p in providers}
        if downloaded:
            log.append('Downloaded: ' + ', '.join(downloaded))
        if failed:
            log.append('Failed: ' + ', '.join(failed))
        log.append('GTFS in graph: ' + (', '.join(names[i] for i in staged_ids) or '-'))

        if not staged_ids:
            log.append('No GTFS file available, graph not rebuilt.')
            set_status(ST_ERROR, '\n'.join(log))
            return {'refresh': False, 'status': ST_ERROR}

        statusModel, _ = GTFSstatus.objects.get_or_create(name='update')
        sig = gtfs_files.signature(staged_ids)
        if sig == statusModel.last_build_signature and not force:
            logger.info('GTFS have not changed')
            set_status(ST_ERROR if failed else ST_UNCHANGED, '\n'.join(log))
            return {'refresh': False, 'status': ST_UNCHANGED}

        result = _execute_script(GTFS_SCRIPT)
        log.append('$ ' + GTFS_SCRIPT)
        log.append(result['output'])
        if not result['success']:
            log.append(result['error'])
            set_status(ST_ERROR, '\n'.join(log))
            return {'refresh': False, 'status': ST_ERROR}

        GTFSstatus.objects.filter(name='update').update(last_build_signature=sig)
        set_status(ST_ERROR if failed else ST_REBUILT, '\n'.join(log))
        return {'refresh': True, 'status': ST_ERROR if failed else ST_REBUILT}

    except Exception as e:
        logger.exception('Error refreshing trip planner')
        set_status(ST_ERROR, str(e))
        return {'refresh': False, 'status': ST_ERROR, 'error': str(e)}


@celery_app.task(bind=True)
def execute_gtfs_scripts(sender):
    return _execute_script(GTFS_SCRIPT)


def _execute_script(cmd):
    """Run GTFS_SCRIPT through bash (so wildcards, pipes, etc. work).
    Execution stops at the first failing command (bash -e)."""
    try:
        logger.info('Executing GTFS script: %s', cmd)
        env = dict(os.environ, GTFS_DIR=gtfs_dir())
        if OTP_BUILD_XMX:
            env['OTP_BUILD_XMX'] = OTP_BUILD_XMX
        # own process group, so the whole script (java included) can be killed on timeout
        proc = subprocess.Popen(['bash', '-e', '-c', cmd], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, universal_newlines=True, env=env,
                                start_new_session=True)
        deadline = time.monotonic() + GTFS_SCRIPT_TIMEOUT
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=HEARTBEAT)
                break
            except subprocess.TimeoutExpired:
                heartbeat()  # keeps the page showing "Running" (see stale_after)
                if time.monotonic() > deadline:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    stdout, stderr = proc.communicate()
                    return {'success': False, 'output': ((stdout or '') + (stderr or '')).strip(),
                            'error': 'GTFS script killed after {0} s (GTFS_SCRIPT_TIMEOUT)'.format(GTFS_SCRIPT_TIMEOUT)}
        output = (stdout or '') + (stderr or '')
        if stdout:
            logger.info(stdout)
        if stderr:
            logger.warning(stderr)
        if proc.returncode != 0:
            return {'success': False, 'output': output.strip(),
                    'error': 'GTFS script exit code {0}'.format(proc.returncode)}
        return {'success': True, 'output': output.strip()}
    except Exception as e:
        logger.exception('Error executing GTFS script')
        return {'success': False, 'output': '', 'error': str(e)}
