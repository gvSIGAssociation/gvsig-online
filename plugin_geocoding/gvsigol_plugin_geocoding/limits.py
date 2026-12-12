# -*- coding: utf-8 -*-
"""Tiempos máximos (en segundos) de las consultas a servicios y almacenes de datos.

Antes no había ninguno: son amplios a propósito, para cortar lo que está colgado y no lo que solo es lento.
"""

HTTP_TIMEOUT = (10, 30)         # servicios de geocodificación: conexión y lectura
SOLR_ADMIN_TIMEOUT = 30         # órdenes de administración de Solr
DB_CONNECT_TIMEOUT = 10
DB_STATEMENT_TIMEOUT = 30       # cada consulta de «Simple geocoder»
DB_MAX_IDLE = 240               # una conexión parada más tiempo se cambia por una nueva
API_RATE = '300/min'            # peticiones por IP a la API (api.py)
MAX_QUERY_LENGTH = 200
SEARCH_TIMEOUT = 40             # búsqueda en varios proveedores: los que no lleguen a tiempo se descartan
