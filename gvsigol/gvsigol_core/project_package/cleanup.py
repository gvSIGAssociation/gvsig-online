# -*- coding: utf-8 -*-
"""Limpieza de ficheros de paquetes de proyecto.

- remove_job_files: borra la carpeta de trabajo (paquete descomprimido) y,
  si se pide, el ZIP subido de una importación.
- purge_import_files: tarea diaria. Borra lo que dejan las importaciones
  terminadas, fallidas o abandonadas, y saca de las carpetas públicas antiguas
  (MEDIA_ROOT/project_package_exports y MEDIA_ROOT/project_packages/incoming,
  que Apache servía sin login) los ZIPs que aún queden allí.

Solo se borra dentro de las carpetas propias de los paquetes; cualquier otra
ruta guardada en un trabajo se ignora.
"""
import glob
import logging
import os
import shutil
import tempfile
import time
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

LOG = logging.getLogger('gvsigol')

DEFAULT_RETENTION_DAYS = 7


def retention_days():
    try:
        return max(1, int(getattr(settings, 'GVSIGOL_PROJECT_PACKAGE_RETENTION_DAYS', DEFAULT_RETENTION_DAYS)))
    except (TypeError, ValueError):
        return DEFAULT_RETENTION_DAYS


def _private_root():
    return os.path.realpath(os.path.join(settings.MEDIA_ROOT, 'restricted', 'project_packages'))


def _legacy_roots():
    return [
        os.path.realpath(os.path.join(settings.MEDIA_ROOT, 'project_package_exports')),
        os.path.realpath(os.path.join(settings.MEDIA_ROOT, 'project_packages', 'incoming')),
    ]


def _is_within(path, root):
    try:
        return os.path.commonpath([os.path.realpath(path), root]) == root
    except ValueError:
        return False


def _owned_path(path):
    """True si la ruta es de los paquetes (y por tanto se puede borrar)."""
    if not path:
        return False
    real = os.path.realpath(path)
    if _is_within(real, _private_root()) and real != _private_root():
        return True
    if any(_is_within(real, root) and real != root for root in _legacy_roots()):
        return True
    # Carpetas de trabajo antiguas: /tmp/pkgimp_*
    tmp = os.path.realpath(tempfile.gettempdir())
    return os.path.dirname(real) == tmp and os.path.basename(real).startswith('pkgimp_')


def _remove(path):
    if not _owned_path(path):
        if path:
            LOG.warning('project package cleanup: refusing to delete %s', path)
        return False
    try:
        if os.path.isdir(path):
            shutil.rmtree(path)
            return True
        if os.path.isfile(path):
            os.remove(path)
            return True
    except OSError:
        LOG.warning('project package cleanup: could not delete %s', path, exc_info=True)
    return False


def remove_job_files(job, keep_zip=True):
    """Borra la carpeta descomprimida (y el ZIP si keep_zip=False) de una importación."""
    from gvsigol_core.models import ProjectPackageImportJob

    removed = []
    if job.extract_dir and _remove(job.extract_dir):
        removed.append(job.extract_dir)
    if not keep_zip and job.zip_path and _remove(job.zip_path):
        removed.append(job.zip_path)
    if job.extract_dir:
        ProjectPackageImportJob.objects.filter(pk=job.pk).update(extract_dir=None)
        job.extract_dir = None
    return removed


def _old(path, cutoff_ts):
    try:
        return os.path.getmtime(path) < cutoff_ts
    except OSError:
        return False


def _move_into_private(path, sub):
    from gvsigol_core.project_package.safety import private_storage_dir

    dest = os.path.join(private_storage_dir(sub), os.path.basename(path))
    shutil.move(path, dest)
    return dest


def purge_import_files(days=None, dry_run=False, log=None):
    """Limpieza periódica. Devuelve la lista de acciones (texto) realizadas."""
    from gvsigol_core.models import ProjectPackageExportJob, ProjectPackageImportJob

    days = days or retention_days()
    cutoff = timezone.now() - timedelta(days=days)
    cutoff_ts = time.time() - days * 86400
    actions = []

    def _do(text, fn, *args):
        actions.append(('[DRY-RUN] ' if dry_run else '') + text)
        if log:
            log(actions[-1])
        if not dry_run:
            try:
                return fn(*args)
            except Exception:
                LOG.warning('project package cleanup: %s failed', text, exc_info=True)
        return None

    # 1. Importaciones terminadas: no necesitan nada en disco.
    #    Fallidas o sin lanzar: se conservan unos días (se pueden relanzar).
    St = ProjectPackageImportJob
    done = St.objects.filter(status=St.ST_COMMITTED)
    stale = St.objects.filter(
        status__in=[St.ST_DRAFT, St.ST_PREFLIGHT_OK, St.ST_FAILED], created_at__lt=cutoff,
    )
    referenced = set()
    for job in St.objects.all().only('id', 'status', 'created_at', 'zip_path', 'extract_dir'):
        for p in (job.zip_path, job.extract_dir):
            if p:
                referenced.add(os.path.realpath(p))
    for qs in (done, stale):
        for job in qs.only('id', 'zip_path', 'extract_dir'):
            for p in (job.extract_dir, job.zip_path):
                if p and os.path.exists(p):
                    _do('Delete import file %s (job %s)' % (p, job.id), _remove, p)
            if job.extract_dir and not dry_run:
                St.objects.filter(pk=job.pk).update(extract_dir=None)

    # 2. Restos sin trabajo: carpetas de trabajo y ZIPs subidos huérfanos, /tmp/pkgimp_*.
    private = _private_root()
    candidates = (
        glob.glob(os.path.join(private, 'work', '*'))
        + glob.glob(os.path.join(private, 'incoming', '*'))
        + glob.glob(os.path.join(tempfile.gettempdir(), 'pkgimp_*'))
    )
    for path in candidates:
        if os.path.realpath(path) not in referenced and _old(path, cutoff_ts):
            _do('Delete orphan import file %s' % path, _remove, path)

    # 3. Carpetas públicas antiguas: los ZIPs de exportaciones aún descargables
    #    se mueven a la carpeta privada; el resto se borra.
    legacy_exports, legacy_incoming = _legacy_roots()
    export_jobs = {
        os.path.realpath(j.zip_path): j
        for j in ProjectPackageExportJob.objects.exclude(zip_path='').only('id', 'zip_path', 'status')
    }
    for path in glob.glob(os.path.join(legacy_exports, '*')):
        job = export_jobs.get(os.path.realpath(path))
        if job is not None and job.status == ProjectPackageExportJob.ST_DONE:
            def _move_export(p=path, j=job):
                dest = _move_into_private(p, 'exports')
                ProjectPackageExportJob.objects.filter(pk=j.pk).update(zip_path=dest)
            _do('Move export ZIP %s to private storage' % path, _move_export)
        else:
            _do('Delete legacy export file %s' % path, _remove, path)
    import_jobs = {
        os.path.realpath(j.zip_path): j
        for j in St.objects.exclude(zip_path='').only('id', 'zip_path', 'status')
    }
    for path in glob.glob(os.path.join(legacy_incoming, '*')):
        job = import_jobs.get(os.path.realpath(path))
        if job is not None and job.status in (St.ST_DRAFT, St.ST_PREFLIGHT_OK, St.ST_RUNNING):
            if job.status == St.ST_RUNNING:
                continue  # en uso: se moverá en la próxima pasada
            def _move_import(p=path, j=job):
                dest = _move_into_private(p, 'incoming')
                St.objects.filter(pk=j.pk).update(zip_path=dest)
            _do('Move uploaded ZIP %s to private storage' % path, _move_import)
        else:
            _do('Delete legacy uploaded file %s' % path, _remove, path)

    # 4. ZIPs de exportaciones terminadas: se pueden descargar durante los días
    #    de retención (lo que dice el manual y muestra el historial) y luego se borran.
    for job in ProjectPackageExportJob.objects.filter(
        status=ProjectPackageExportJob.ST_DONE, created_at__lt=cutoff,
    ).exclude(zip_path=''):
        if os.path.isfile(job.zip_path):
            _do('Delete expired export ZIP %s' % job.zip_path, _remove, job.zip_path)

    # 5. ZIPs de exportaciones fallidas o canceladas.
    for job in ProjectPackageExportJob.objects.filter(status=ProjectPackageExportJob.ST_FAILED).exclude(zip_path=''):
        if os.path.isfile(job.zip_path):
            _do('Delete failed export ZIP %s' % job.zip_path, _remove, job.zip_path)

    if actions:
        LOG.info('project package cleanup: %d action(s)', len(actions))
    return actions
