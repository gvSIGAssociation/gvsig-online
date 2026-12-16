# -*- coding: utf-8 -*-
"""
Valores por defecto del conversor. Se pueden sobrescribir en settings de Django
o con variables de entorno del mismo nombre.
"""
import os


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# Tamaño máximo del fichero subido (MB).
FORMATCONVERTER_MAX_UPLOAD_MB = _int('FORMATCONVERTER_MAX_UPLOAD_MB', 100)
# Tamaño máximo descomprimido de un ZIP (MB), contra zip bombs.
FORMATCONVERTER_MAX_UNZIPPED_MB = _int('FORMATCONVERTER_MAX_UNZIPPED_MB', 500)
# Minutos que se conserva un fichero subido para inspeccionarlo y convertirlo.
FORMATCONVERTER_TTL_MINUTES = _int('FORMATCONVERTER_TTL_MINUTES', 60)
# Elementos máximos de la vista previa en el mapa.
FORMATCONVERTER_PREVIEW_LIMIT = _int('FORMATCONVERTER_PREVIEW_LIMIT', 2000)
# Peticiones por cliente (IP) sin sesión. Una o varias ventanas separadas por
# comas: '60/min,600/hour' (unidades: s, min, hour, day).
FORMATCONVERTER_RATE = os.environ.get('FORMATCONVERTER_RATE', '60/min,600/hour')
# Carpeta de trabajo; vacío = <tmp del sistema>/gvsigol_formatconverter.
# No debe estar servida por el servidor web.
FORMATCONVERTER_WORK_DIR = os.environ.get('FORMATCONVERTER_WORK_DIR', '')

# --- Protecciones ---------------------------------------------------------
# Tiempo máximo (s) de cada ejecución de gdaltools: un fichero preparado a
# propósito no puede dejar un proceso del servidor bloqueado.
FORMATCONVERTER_GDAL_TIMEOUT_S = _int('FORMATCONVERTER_GDAL_TIMEOUT_S', 300)
# Espacio máximo (MB) de toda la carpeta de trabajo. Al superarlo se rechazan
# subidas y resultados nuevos hasta que caduquen los anteriores.
FORMATCONVERTER_MAX_WORK_DIR_MB = _int('FORMATCONVERTER_MAX_WORK_DIR_MB', 5120)
# Resultados del cálculo temporal (los únicos convertibles sin sesión):
# minutos que se conservan y tamaño máximo de cada uno (MB).
FORMATCONVERTER_RESULT_TTL_MINUTES = _int('FORMATCONVERTER_RESULT_TTL_MINUTES', 15)
FORMATCONVERTER_RESULT_MAX_MB = _int('FORMATCONVERTER_RESULT_MAX_MB', 100)
# Proxies delante de Django y redes exentas: gvsigol_core/public_api/defaults.py
# (PUBLIC_API_NUM_PROXIES, PUBLIC_API_EXEMPT_NETWORKS).

# --- Endpoints públicos (sin sesión) ----------------------------------------
# Espacio máximo (MB) que puede ocupar en el servidor lo generado por un mismo
# cliente sin sesión (resultados del cálculo temporal y sus conversiones). Al
# superarlo no puede generar más hasta que se borre lo anterior (caduca a los
# FORMATCONVERTER_RESULT_TTL_MINUTES).
FORMATCONVERTER_CLIENT_QUOTA_MB = _int('FORMATCONVERTER_CLIENT_QUOTA_MB', 300)
# Minutos entre limpiezas periódicas (Celery beat) de lo caducado.
FORMATCONVERTER_CLEANUP_EVERY_MINUTES = _int('FORMATCONVERTER_CLEANUP_EVERY_MINUTES', 5)
# Peticiones por cliente sin sesión del cálculo temporal (calcula y genera datos)
# y de los endpoints de ayuda de la calculadora (vista previa, cardinalidad…).
CALCULATED_TEMPORARY_RATE = os.environ.get('CALCULATED_TEMPORARY_RATE', '30/min,300/hour')
CALCULATED_HELPER_RATE = os.environ.get('CALCULATED_HELPER_RATE', '120/min,2000/hour')

# --- Conversión asíncrona (Celery) ----------------------------------------
# Cola de Celery de los trabajos de conversión y tiempo máximo de un trabajo (s).
FORMATCONVERTER_CELERY_QUEUE = os.environ.get('FORMATCONVERTER_CELERY_QUEUE', 'celery')
FORMATCONVERTER_JOB_TIMEOUT_S = _int('FORMATCONVERTER_JOB_TIMEOUT_S', 900)
# Consultas por minuto y cliente del estado de los trabajos (el navegador sondea).
FORMATCONVERTER_JOB_POLL_RATE = os.environ.get('FORMATCONVERTER_JOB_POLL_RATE', '300/min')
