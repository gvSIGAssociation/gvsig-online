# -*- coding: utf-8 -*-
"""
Programación periódica de procesos: las tareas nacen con última ejecución.

Con last_run_at vacío, django-celery-beat toma «ahora» cada vez que reconstruye sus entradas (al
cambiar cualquier tarea periódica) y no lo guarda: si otra tarea cambia la programación cada minuto,
un proceso «cada 5 minutos» no vence nunca. Sin BD: los modelos se crean sin guardar.
"""
from datetime import timedelta
from unittest import mock

from django.test import SimpleTestCase
from django.utils import timezone
from django_celery_beat.models import CrontabSchedule, IntervalSchedule, PeriodicTask
from django_celery_beat.schedulers import ModelEntry

from gvsigol_plugin_geoetl import views


def entrada(last_run_at):
    tarea = PeriodicTask(name='t', task='x', interval=IntervalSchedule(every=5, period=IntervalSchedule.MINUTES),
                         last_run_at=last_run_at)
    return ModelEntry(tarea)


class ModelEntryTests(SimpleTestCase):
    """Comportamiento de django-celery-beat en el que se basa la corrección."""

    def test_sin_ultima_ejecucion_cada_reconstruccion_reinicia_la_cuenta(self):
        # Reconstruida justo ahora (como tras un «Schedule changed»): no vence aunque lleve horas creada
        due, _ = entrada(None).is_due()
        self.assertFalse(due)

    def test_con_ultima_ejecucion_guardada_vence_a_su_hora(self):
        due, _ = entrada(timezone.now() - timedelta(minutes=6)).is_due()
        self.assertTrue(due)
        due, _ = entrada(timezone.now() - timedelta(minutes=2)).is_due()
        self.assertFalse(due)


class FakeRequest:
    def __init__(self, post):
        self.POST = post


class SavePeriodicWorkspaceTests(SimpleTestCase):

    def setUp(self):
        self.workspace = mock.Mock(id=7, workspace='[]', parameters=None, concat=False)
        self.workspace.name = 'proceso'
        self.create = mock.patch.object(views.PeriodicTask.objects, 'create').start()
        mock.patch.object(views.IntervalSchedule.objects, 'get_or_create',
                          side_effect=lambda **kw: (IntervalSchedule(**kw), True)).start()
        mock.patch.object(views.CrontabSchedule.objects, 'get_or_create',
                          side_effect=lambda **kw: (CrontabSchedule(**kw), True)).start()
        mock.patch.object(views.ETLstatus.objects, 'get_or_create',
                          return_value=(mock.Mock(name='status'), True)).start()
        self.addCleanup(mock.patch.stopall)
        # sin transacción: la función real va envuelta en transaction.atomic
        self.save = views.save_periodic_workspace.__wrapped__

    def _guardar(self, post):
        antes = timezone.now()
        self.save(FakeRequest(dict(post, username='u', workspace='[]')), self.workspace)
        despues = timezone.now()
        self.create.assert_called_once()
        kwargs = self.create.call_args.kwargs
        self.assertIsNotNone(kwargs.get('last_run_at'))
        self.assertTrue(antes <= kwargs['last_run_at'] <= despues)
        return kwargs

    def test_intervalo_nace_con_ultima_ejecucion(self):
        kwargs = self._guardar({'day': 'every', 'interval': '5', 'unit': 'minutes'})
        self.assertEqual(kwargs['interval'].every, 5)
        self.assertEqual(kwargs['name'], 'gvsigol_plugin_geoetl.proceso.7')

    def test_crontab_nace_con_ultima_ejecucion(self):
        kwargs = self._guardar({'day': 'monday', 'time': '10:30:00'})
        self.assertEqual(kwargs['crontab'].hour, 10)
