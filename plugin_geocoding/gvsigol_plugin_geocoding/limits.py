# -*- coding: utf-8 -*-
"""Tiempos máximos (en segundos) de las consultas a servicios y almacenes de datos."""

HTTP_TIMEOUT = (4, 10)          # servicios de geocodificación: conexión y lectura
SOLR_ADMIN_TIMEOUT = 30         # órdenes de administración de Solr
DB_CONNECT_TIMEOUT = 5
DB_STATEMENT_TIMEOUT = 15       # cada consulta de «Simple geocoder»
DB_MAX_IDLE = 240               # una conexión parada más tiempo se cambia por una nueva
SEARCH_TIMEOUT = 12             # búsqueda en varios proveedores: los que no lleguen a tiempo se descartan
