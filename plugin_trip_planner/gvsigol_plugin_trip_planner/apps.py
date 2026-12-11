# -*- coding: utf-8 -*-
from django.apps import AppConfig

class GvsigolTripPlanner(AppConfig):
    name = 'gvsigol_plugin_trip_planner'
    verbose_name = "Plugin Trip Planner"
    label = 'gvsigol_plugin_trip_planner'

    def ready(self):
        # Restart the local OTP when the shared graph changes (only if configured)
        from . import otp_watch
        otp_watch.start()
