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