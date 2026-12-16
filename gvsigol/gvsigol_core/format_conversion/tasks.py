# -*- coding: utf-8 -*-
"""
Tarea de Celery de la conversión de formatos. Se registra al importarse desde
gvsigol_core/tasks.py (autodiscover solo busca el tasks.py de cada app).
"""
from gvsigol.celery import app

from . import service

_JOB_TIMEOUT = service.setting('FORMATCONVERTER_JOB_TIMEOUT_S')


@app.task(
    bind=True,
    name='gvsigol_core.format_conversion.run_conversion_job',
    soft_time_limit=_JOB_TIMEOUT,
    time_limit=_JOB_TIMEOUT + 60,
    acks_late=True,
)
def run_conversion_job(self, job_id):
    service.run_job(job_id)


@app.task(name='gvsigol_core.format_conversion.cleanup_expired')
def cleanup_expired():
    """Borra subidas, resultados y conversiones caducados (Celery beat)."""
    service.cleanup_expired()
