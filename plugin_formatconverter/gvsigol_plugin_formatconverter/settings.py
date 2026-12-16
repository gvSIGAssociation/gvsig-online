# -*- coding: utf-8 -*-
"""
Ajustes del conversor de formatos. Todos se pueden sobrescribir con variables
de entorno (o en settings de Django con el mismo nombre).
"""
import os


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# Tamaño máximo del fichero subido (MB). La API es anónima: mantenerlo acotado.
FORMATCONVERTER_MAX_UPLOAD_MB = _int('FORMATCONVERTER_MAX_UPLOAD_MB', 100)
# Tamaño máximo descomprimido de un ZIP (MB), contra zip bombs.
FORMATCONVERTER_MAX_UNZIPPED_MB = _int('FORMATCONVERTER_MAX_UNZIPPED_MB', 500)
# Tiempo máximo de cada ogr2ogr / ogrinfo (segundos).
FORMATCONVERTER_TIMEOUT = _int('FORMATCONVERTER_TIMEOUT', 300)
# Minutos que se conserva un fichero subido para inspeccionarlo y convertirlo.
FORMATCONVERTER_TTL_MINUTES = _int('FORMATCONVERTER_TTL_MINUTES', 60)
# Elementos máximos de la vista previa en el mapa.
FORMATCONVERTER_PREVIEW_LIMIT = _int('FORMATCONVERTER_PREVIEW_LIMIT', 2000)
# Peticiones por minuto y cliente (IP).
FORMATCONVERTER_RATE = os.environ.get('FORMATCONVERTER_RATE', '60/min')
# Carpeta de trabajo; vacío = <tmp del sistema>/gvsigol_formatconverter.
# No debe estar servida por el servidor web.
FORMATCONVERTER_WORK_DIR = os.environ.get('FORMATCONVERTER_WORK_DIR', '')
