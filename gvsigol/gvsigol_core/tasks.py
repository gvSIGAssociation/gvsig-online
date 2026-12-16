from .models import SharedView
from django.utils import timezone
from gvsigol.celery import app as celery_app
from django_celery_beat.models import CrontabSchedule, PeriodicTask

@celery_app.on_after_finalize.connect
def setup_periodic_tasks(sender, **kwargs):
    my_task_name = 'gvsigol_core.tasks.clean_shared_views'
    schedule, _ = CrontabSchedule.objects.get_or_create(
        minute='01',
        hour='0',
        day_of_week='*',
        day_of_month='*',
        month_of_year='*'
    )
    PeriodicTask.objects.get_or_create(
        name=my_task_name,
        task=my_task_name,
        defaults={'crontab': schedule}
    )

    # Limpieza diaria de ficheros de paquetes de proyecto (ZIPs y carpetas de trabajo).
    purge_task_name = 'gvsigol_project_package.tasks.purge_project_package_files'
    purge_schedule, _ = CrontabSchedule.objects.get_or_create(
        minute='15',
        hour='3',
        day_of_week='*',
        day_of_month='*',
        month_of_year='*'
    )
    PeriodicTask.objects.get_or_create(
        name=purge_task_name,
        task=purge_task_name,
        defaults={'crontab': purge_schedule}
    )

    # Limpieza periódica de la carpeta de trabajo de la conversión de formatos
    # (resultados del cálculo temporal y sus conversiones, subidas caducadas)
    from gvsigol_core.format_conversion.service import setting as conversion_setting
    every = max(1, int(conversion_setting('FORMATCONVERTER_CLEANUP_EVERY_MINUTES')))
    cleanup_task_name = 'gvsigol_core.format_conversion.cleanup_expired'
    cleanup_schedule, _ = CrontabSchedule.objects.get_or_create(
        minute='*/{0}'.format(every),
        hour='*',
        day_of_week='*',
        day_of_month='*',
        month_of_year='*'
    )
    PeriodicTask.objects.update_or_create(
        name=cleanup_task_name,
        defaults={'task': cleanup_task_name, 'crontab': cleanup_schedule,
                  'queue': conversion_setting('FORMATCONVERTER_CELERY_QUEUE')}
    )

@celery_app.task(bind=True)
def clean_shared_views(self):
    now = timezone.now()
    SharedView.objects.filter(expiration_date__lt=now).delete()


# Make project-package async tasks visible to Celery autodiscovery
from gvsigol_core.project_package.tasks import (  # noqa: F401, E402
    export_project_task,
    import_project_task,
    preflight_import_task,
    purge_project_package_files,
)
# Conversión de formatos (trabajos asíncronos)
from gvsigol_core.format_conversion.tasks import run_conversion_job, cleanup_expired  # noqa: F401, E402
