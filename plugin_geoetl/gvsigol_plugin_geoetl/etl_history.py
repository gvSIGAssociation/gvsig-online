"""Historial de ejecuciones de los procesos ETL.

Cada ejecución (desde la lista, el editor o programada) deja una fila ETLrun. Se conservan solo las
ETL_RUN_HISTORY_KEEP más recientes de todos los procesos juntos: al abrir una nueva se borran las que
sobran.

El motor abre la fila al empezar y la cierra al acabar con el estado de su ETLstatus. Si el worker
muere a medias, la fila se queda abierta: reconcile() la cierra la próxima vez que se consulta el
historial, con lo que diga ETLstatus (o como interrumpida si ya hay otra ejecución más reciente).
"""
import logging

from django.utils import timezone

from .settings import ETL_RUN_HISTORY_KEEP

logger = logging.getLogger('gvsigol')

RUNNING = ('Running', 'Stopping')
FINISHED = ('Success', 'Error', 'Cancelled')
INTERRUPTED_MESSAGE = 'Interrupted: the process ended without reporting its result'

UNSAVED_CANVAS_PREFIX = 'current_canvas.'


def _models():
    from .models import ETLrun, ETLstatus
    return ETLrun, ETLstatus


def trigger_of(kwargs):
    """Quién lanzó la ejecución, a partir de los kwargs de la tarea."""
    trigger = kwargs.get('trigger')
    if trigger:
        return trigger
    # Las tareas programadas se guardan sin auth_username (ver save_periodic_workspace)
    return 'editor' if kwargs.get('auth_username') else 'scheduled'


def start_run(status_model, name, trigger, launched_by, concat=False):
    """Abre la fila de historial de una ejecución. Devuelve su id, o None si no se ha podido."""
    try:
        ETLrun, _ = _models()
        _close_open(status_model.pk, interrupted=True)
        run = ETLrun.objects.create(
            status_row=status_model.pk,
            id_ws=status_model.id_ws,
            # Un canvas sin guardar no tiene nombre: la lista lo enseña como tal
            name=(name if status_model.id_ws is None else (name or status_model.name or ''))[:250],
            concat=bool(concat),
            trigger=(trigger or '')[:20],
            launched_by=(launched_by or '')[:150],
            started_at=status_model.last_exec or timezone.now(),
            status='Running',
        )
        prune()
        return run.pk
    except Exception:
        logger.exception('ETL history: could not open the run of ETLstatus %s', getattr(status_model, 'pk', None))
        return None


def finish_run(run_id, node_counts=None):
    """Cierra la fila con el estado final de su ETLstatus."""
    if not run_id:
        return
    try:
        ETLrun, ETLstatus = _models()
        run = ETLrun.objects.filter(pk=run_id).first()
        if run is None or run.ended_at is not None:
            return
        status = ETLstatus.objects.filter(pk=run.status_row).first()
        _close(run, status, node_counts=node_counts)
    except Exception:
        logger.exception('ETL history: could not close run %s', run_id)


def _close(run, status, node_counts=None, interrupted=False):
    if status is not None and status.status in FINISHED and not interrupted:
        run.status = status.status
        run.message = status.message or ''
        run.ended_at = status.last_end or timezone.now()
    else:
        # Sin estado final: la ejecución se cortó (worker caído, reinicio…)
        run.status = 'Error'
        run.message = INTERRUPTED_MESSAGE
        run.ended_at = timezone.now()
    if node_counts is None and status is not None:
        node_counts = status.node_counts
    if node_counts is not None:
        run.node_counts = node_counts
    run.save()


def _close_open(status_row, interrupted=False):
    """Cierra las filas abiertas de ese ETLstatus (antes de abrir otra)."""
    ETLrun, ETLstatus = _models()
    status = ETLstatus.objects.filter(pk=status_row).first()
    for run in ETLrun.objects.filter(status_row=status_row, ended_at__isnull=True):
        _close(run, status, interrupted=interrupted or status is None or status.status in RUNNING)


def reconcile():
    """Cierra las filas abiertas cuyo proceso ya no se está ejecutando."""
    try:
        ETLrun, ETLstatus = _models()
        open_runs = list(ETLrun.objects.filter(ended_at__isnull=True))
        if not open_runs:
            return
        statuses = {s.pk: s for s in ETLstatus.objects.filter(pk__in={r.status_row for r in open_runs})}
        for run in open_runs:
            status = statuses.get(run.status_row)
            if status is not None and status.status in RUNNING:
                # Sigue en marcha, salvo que la ejecución en curso haya empezado después que esta
                if status.last_exec and run.started_at and status.last_exec > run.started_at:
                    _close(run, status, interrupted=True)
                continue
            if status is not None and status.last_exec and run.started_at and status.last_exec > run.started_at:
                _close(run, status, interrupted=True)
            else:
                _close(run, status)
    except Exception:
        logger.exception('ETL history: could not reconcile open runs')


def prune(keep=None):
    """Borra las filas que sobran: se quedan las `keep` más recientes de todos los procesos."""
    ETLrun, _ = _models()
    keep = keep or ETL_RUN_HISTORY_KEEP
    old_ids = list(ETLrun.objects.order_by('-started_at', '-id').values_list('pk', flat=True)[keep:])
    if old_ids:
        ETLrun.objects.filter(pk__in=old_ids).delete()


def runs_for(user, visible_ws_ids):
    """Filas que puede ver el usuario: las de sus procesos y las de su canvas sin guardar."""
    ETLrun, ETLstatus = _models()
    reconcile()
    qs = ETLrun.objects.all()
    if not user.is_superuser:
        own_canvas = list(ETLstatus.objects.filter(
            name=UNSAVED_CANVAS_PREFIX + user.username).values_list('pk', flat=True))
        from django.db.models import Q
        qs = qs.filter(Q(id_ws__in=list(visible_ws_ids)) | Q(id_ws__isnull=True, status_row__in=own_canvas))
    return list(qs.order_by('-started_at', '-id')[:ETL_RUN_HISTORY_KEEP])


def as_dict(run, names=None):
    duration = run.duration()
    if duration is None and run.ended_at is None and run.started_at:
        elapsed = int(round((timezone.now() - run.started_at).total_seconds()))
    else:
        elapsed = None
    return {
        'id': run.pk,
        'id_ws': run.id_ws,
        'name': (names or {}).get(run.id_ws) or run.name,
        'concat': run.concat,
        'trigger': run.trigger,
        'launched_by': run.launched_by,
        'started_at': run.started_at.isoformat() if run.started_at else None,
        'ended_at': run.ended_at.isoformat() if run.ended_at else None,
        'duration': duration,
        'elapsed': elapsed,
        'status': run.status,
        'message': run.message,
    }
