# -*- coding: utf-8 -*-
"""Respuestas guardadas en la base de datos, comunes a todos los procesos del servidor.

Solo ahorra peticiones: si la tabla no está disponible, se pregunta al servicio como si no existiera.
"""
import hashlib
import json
import logging
import random
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .models import CachedResponse

logger = logging.getLogger('gvsigol')

RESULTS_HOURS = 7 * 24
EMPTY_HOURS = 1             # sin resultados: puede ser algo pasajero del servicio
MAX_ROWS = 50000
PURGE_PROBABILITY = 0.01    # de cada escritura


def cached(key, load):
    """La respuesta guardada para `key` o, si no hay, la de `load()`, que se guarda. Ambas, valores JSON.

    Los errores de `load()` no se guardan.
    """
    key = hashlib.sha256(json.dumps(key).encode('utf-8')).hexdigest()
    value = _read(key)
    if value is None:
        value = load()
        _write(key, value)
    return value


def _read(key):
    try:
        with transaction.atomic():  # un fallo aquí no estropea la transacción de quien llama
            row = CachedResponse.objects.filter(key=key, expires__gt=timezone.now()).first()
        return json.loads(row.value) if row else None
    except Exception:
        logger.warning('geocoding: no se puede leer la caché', exc_info=True)
        return None


def _write(key, value):
    expires = timezone.now() + timedelta(hours=RESULTS_HOURS if value else EMPTY_HOURS)
    try:
        with transaction.atomic():
            CachedResponse.objects.update_or_create(key=key, defaults={'value': json.dumps(value), 'expires': expires})
            if random.random() < PURGE_PROBABILITY:
                purge()
    except Exception:
        logger.warning('geocoding: no se puede escribir en la caché', exc_info=True)


def purge():
    """Borra lo caducado y, si aún hay demasiado, lo que antes caduca."""
    CachedResponse.objects.filter(expires__lte=timezone.now()).delete()
    extra = CachedResponse.objects.order_by('-expires').values_list('expires', flat=True)[MAX_ROWS:MAX_ROWS + 1]
    for expires in extra:
        CachedResponse.objects.filter(expires__lte=expires).delete()
