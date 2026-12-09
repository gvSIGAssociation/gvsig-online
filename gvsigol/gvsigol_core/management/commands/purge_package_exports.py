# -*- coding: utf-8 -*-
"""
Management command: purge old project-package export ZIPs and activity log rows.

Usage:
    python manage.py purge_package_exports
    python manage.py purge_package_exports --keep 500  # por defecto, GVSIGOL_PROJECT_PACKAGE_ACTIVITY_KEEP
    python manage.py purge_package_exports --dry-run
    python manage.py purge_package_exports --import-files [--days 7]
"""
import os

from django.core.management.base import BaseCommand

from gvsigol_core.models import ProjectPackageActivityLog, ProjectPackageExportJob
from gvsigol_core.project_package.activity_log import activity_keep


class Command(BaseCommand):
    help = 'Delete old package export ZIPs and activity log rows beyond the keep limit.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--keep', type=int, default=None,
            help='Number of most-recent activity log rows to keep (default: GVSIGOL_PROJECT_PACKAGE_ACTIVITY_KEEP, %d).' % activity_keep(),
        )
        parser.add_argument(
            '--import-files', action='store_true',
            help='Also delete uploaded ZIPs and work folders of old imports, and move '
                 'ZIPs out of the old public folders (same as the daily task).',
        )
        parser.add_argument(
            '--days', type=int, default=None,
            help='Retention in days for failed or unfinished imports (with --import-files).',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Show what would be deleted without actually deleting.',
        )

    def handle(self, *args, **options):
        keep = options['keep'] or activity_keep()
        dry = options['dry_run']
        prefix = '[DRY-RUN] ' if dry else ''

        # ── 1. Purge old activity log rows ────────────────────────────────
        all_ids = list(
            ProjectPackageActivityLog.objects
            .order_by('-created_at')
            .values_list('id', flat=True)
        )
        keep_ids = set(all_ids[:keep])
        old_entries = ProjectPackageActivityLog.objects.exclude(pk__in=keep_ids)
        old_count = old_entries.count()

        export_job_ids = []
        for entry in old_entries.filter(operation=ProjectPackageActivityLog.OP_EXPORT):
            ej_id = (entry.summary_json or {}).get('export_job_id')
            if ej_id:
                export_job_ids.append(ej_id)

        if old_count:
            self.stdout.write('%sDeleting %d old activity log row(s).' % (prefix, old_count))
            if not dry:
                old_entries.delete()
        else:
            self.stdout.write('Activity log is within the limit (%d rows, keep=%d).' % (len(all_ids), keep))

        # ── 2. Delete ZIPs and export job rows for purged entries ─────────
        for ej_id in export_job_ids:
            try:
                ej = ProjectPackageExportJob.objects.get(pk=ej_id)
                if ej.zip_path and os.path.isfile(ej.zip_path):
                    self.stdout.write('%sDelete ZIP: %s' % (prefix, ej.zip_path))
                    if not dry:
                        os.remove(ej.zip_path)
                if not dry:
                    ej.delete()
                else:
                    self.stdout.write('[DRY-RUN] Would delete ExportJob %s' % ej_id)
            except ProjectPackageExportJob.DoesNotExist:
                pass

        # ── 3. Orphaned export ZIPs (job rows not in any activity log) ────
        referenced_job_ids = set(
            str(v)
            for v in ProjectPackageActivityLog.objects
            .filter(operation=ProjectPackageActivityLog.OP_EXPORT)
            .values_list('summary_json__export_job_id', flat=True)
            if v
        )
        # Los trabajos en curso aún no tienen fila en el historial: no son huérfanos.
        orphan_jobs = ProjectPackageExportJob.objects.exclude(pk__in=referenced_job_ids).exclude(
            status__in=[ProjectPackageExportJob.ST_PENDING, ProjectPackageExportJob.ST_RUNNING],
        )
        for ej in orphan_jobs:
            if ej.zip_path and os.path.isfile(ej.zip_path):
                self.stdout.write('%sDelete orphan ZIP: %s' % (prefix, ej.zip_path))
                if not dry:
                    os.remove(ej.zip_path)
            if not dry:
                ej.delete()
            else:
                self.stdout.write('[DRY-RUN] Would delete orphan ExportJob %s' % ej.pk)

        # ── 4. Ficheros de importaciones y carpetas públicas antiguas ──────
        if options.get('import_files'):
            from gvsigol_core.project_package.cleanup import purge_import_files

            actions = purge_import_files(days=options.get('days'), dry_run=dry, log=self.stdout.write)
            if not actions:
                self.stdout.write('No import files to delete.')

        self.stdout.write(self.style.SUCCESS('%sDone.' % prefix))
