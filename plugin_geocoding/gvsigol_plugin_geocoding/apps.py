# -*- coding: utf-8 -*-
from django.apps import AppConfig

class GvsigolGeocodingConfig(AppConfig):
    name = 'gvsigol_plugin_geocoding'
    verbose_name = "Geocodificador"
    label = "gvsigol_plugin_geocoding"

    def ready(self):
        from . import signals  # noqa: F401
