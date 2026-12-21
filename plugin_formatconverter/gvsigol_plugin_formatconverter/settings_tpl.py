# -*- coding: utf-8 -*-
"""
Ajustes del conversor de formatos.

Este fichero no se lee: el conversor usa el núcleo (gvsigol_core.format_conversion), que toma
cada ajuste de los settings de Django y, si no está, de su valor por defecto en
gvsigol_core/format_conversion/defaults.py, donde están todos documentados (tamaños máximos,
caducidad de los ficheros, límites de peticiones, carpeta de trabajo, cola de Celery…). Cada uno
se puede sobrescribir con una variable de entorno o en settings con el mismo nombre, p. ej.
FORMATCONVERTER_MAX_UPLOAD_MB=200.
"""
