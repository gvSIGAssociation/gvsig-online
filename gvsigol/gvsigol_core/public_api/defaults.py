# -*- coding: utf-8 -*-
"""
Valores por defecto de la protección de endpoints públicos. Se pueden
sobrescribir en settings de Django o con variables de entorno del mismo nombre.
"""
import os


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# Proxies inversos delante de Django (Apache, nginx…). Con 1 o más, la IP del
# cliente se toma de X-Forwarded-For; con 0, de REMOTE_ADDR. Si no hay proxy,
# debe ser 0: el cliente podría falsear la cabecera. Si no se define, se usa
# FORMATCONVERTER_NUM_PROXIES (nombre anterior) y, si tampoco, 1.
PUBLIC_API_NUM_PROXIES = os.environ.get('PUBLIC_API_NUM_PROXIES')

# Redes exentas (lista blanca), p. ej. la red interna de un equipo de trabajo:
# sin límites de peticiones ni cuotas. CIDR separados por comas. Por defecto,
# solo el propio servidor (llamadas internas que no pasan por el proxy).
PUBLIC_API_EXEMPT_NETWORKS = os.environ.get(
    'PUBLIC_API_EXEMPT_NETWORKS', '127.0.0.0/8,::1/128')

# Límite general de peticiones sin sesión a cualquier endpoint de la API (DRF):
# una o varias ventanas, '300/min,6000/hour' (unidades: s, min, hour, day).
# Los endpoints que generan datos o hacen cálculos tienen límites propios, más
# estrictos. Holgado a propósito: detrás de un NAT muchos usuarios comparten IP.
PUBLIC_API_RATE = os.environ.get('PUBLIC_API_RATE', '300/min,6000/hour')

# Límites de las vistas Django públicas (sin DRF), por grupos:
# - costosas: generan PDF o ZIP, o hacen peticiones a otras URL o servicios.
PUBLIC_API_HEAVY_RATE = os.environ.get('PUBLIC_API_HEAVY_RATE', '30/min,600/hour')
# - autenticación: inicio de sesión y recuperación de contraseña (fuerza bruta,
#   envío masivo de correos).
PUBLIC_API_AUTH_RATE = os.environ.get('PUBLIC_API_AUTH_RATE', '10/min,100/hour')
